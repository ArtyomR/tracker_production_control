"""Сервис производства: спецификации, доступность, выпуск продукции.

Расчёты — spec.md §8.1 (потребность/доступность), §8.3 (себестоимость выпуска),
FR-13..FR-18 (выпуск), FR-03/FR-04 (спецификации и версии), BR-14/BR-15 (снимок).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..auth.permissions import can_see_field
from ..errors import (
    concurrent_update,
    doc_status,
    duplicate_line,
    forbidden,
    negative_qty,
    not_found,
    required_field,
    unpost_would_negative,
    validation,
    warehouse_type,
)
from ..models import (
    Nomenclature,
    Production,
    ProductionMaterialLine,
    ProductionTask,
    Specification,
    SpecificationItem,
    StockBalance,
    User,
    Warehouse,
)
from ..numbering import next_number
from ..posting import ensure_draft, ensure_editable, mark_posted, mark_unposted, require_posted
from ..serialize import dec_cost, dec_money, dec_qty
from ..types import (
    DOC_STATUS_RU,
    TaskStatus,
    DocStatus,
    DocType,
    MovementType,
    NomenclatureType,
    SpecStatus,
    WarehouseType,
    utcnow,
)
from ..warehouse.stock_engine import (
    AVG_QUANT,
    MONEY_QUANT,
    MovementDraft,
    apply_movements,
    reverse_movements,
)

_CONSUME_TYPES = {WarehouseType.MATERIALS.value, WarehouseType.WORKSHOP.value}


# --- Вспомогательные ----------------------------------------------------------

def get_specification(db: Session, spec_id: int) -> Specification:
    spec = db.get(Specification, spec_id)
    if spec is None:
        raise not_found("Спецификация")
    return spec


def spec_items(db: Session, spec_id: int) -> list[SpecificationItem]:
    return list(
        db.scalars(
            select(SpecificationItem).where(SpecificationItem.specification_id == spec_id)
        ).all()
    )


def _materials_warehouse(db: Session) -> Warehouse | None:
    return db.scalars(
        select(Warehouse).where(Warehouse.type == WarehouseType.MATERIALS.value)
    ).first()


def _avg_cost_map(db: Session, warehouse_id: int, material_ids: set[int]) -> dict[int, Decimal]:
    if not material_ids:
        return {}
    rows = db.execute(
        select(StockBalance.nomenclature_id, StockBalance.avg_cost).where(
            StockBalance.warehouse_id == warehouse_id,
            StockBalance.nomenclature_id.in_(material_ids),
        )
    ).all()
    return {nom_id: avg for nom_id, avg in rows}


def planned_unit_cost(db: Session, spec: Specification) -> Decimal:
    """Плановая себестоимость по текущим средним ценам (FR-03)."""
    items = spec_items(db, spec.id)
    if not items:
        return Decimal(0)
    wh = _materials_warehouse(db)
    avg_map = _avg_cost_map(db, wh.id, {i.material_id for i in items}) if wh else {}
    total = Decimal(0)
    for item in items:
        total += item.qty_per_unit * avg_map.get(item.material_id, Decimal(0))
    return total.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _validate_spec_items(db: Session, items: Sequence[dict]) -> None:
    if not items:
        raise required_field("состав спецификации")
    seen: set[int] = set()
    for line in items:
        nom = db.get(Nomenclature, line["material_id"])
        if nom is None:
            raise not_found("Номенклатура")
        if nom.type != NomenclatureType.MATERIAL.value:
            raise validation(f"«{nom.name}» не является материалом.")
        if line["qty_per_unit"] <= 0:
            raise negative_qty()  # §8.1: норма <= 0 — спецификация некорректна
        if nom.id in seen:
            raise duplicate_line(nom.name)
        seen.add(nom.id)


def _items_from_payload(db: Session, payload_items) -> list[dict]:
    return [
        {
            "material_id": i.material_id,
            "qty_per_unit": Decimal(i.qty_per_unit),
        }
        for i in payload_items
    ]


def spec_in_use(db: Session, spec_id: int) -> bool:
    """Использована ли спецификация в проведенных выпусках или заданиях (FR-04)."""
    from ..models import Production, ProductionTask

    posted = db.scalars(
        select(Production.id).where(
            Production.specification_id == spec_id,
            Production.status == DocStatus.POSTED.value,
        )
    ).first()
    if posted is not None:
        return True
    task = db.scalars(
        select(ProductionTask.id).where(ProductionTask.specification_id == spec_id)
    ).first()
    return task is not None


# --- Спецификации: CRUD и версии ----------------------------------------------

def list_specifications(db: Session, *, user: User) -> list[dict]:
    specs = db.scalars(select(Specification).order_by(Specification.id)).all()
    return [specification_out(db, spec, user=user) for spec in specs]


def specification_out(db: Session, spec: Specification, *, user: User) -> dict:
    product = db.get(Nomenclature, spec.product_id)
    see_cost = can_see_field(user.role, "specification", "planned_unit_cost")
    lines = []
    for item in spec_items(db, spec.id):
        nom = db.get(Nomenclature, item.material_id)
        lines.append(
            {
                "id": item.id,
                "material_id": item.material_id,
                "name": nom.name if nom else f"#{item.material_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "qty_per_unit": dec_qty(item.qty_per_unit),
            }
        )
    out = {
        "id": spec.id,
        "product_id": spec.product_id,
        "product_name": product.name if product else None,
        "product_sku": product.sku if product else None,
        "unit": product.unit if product else "шт",
        "name": spec.name,
        "version": spec.version,
        "status": spec.status,
        "items": lines,
    }
    if see_cost:
        out["planned_unit_cost"] = dec_money(planned_unit_cost(db, spec))
    return out


def create_specification(db: Session, data, *, user: User) -> Specification:
    product = db.get(Nomenclature, data.product_id)
    if product is None:
        raise not_found("Номенклатура")
    if product.type != NomenclatureType.PRODUCT.value:
        raise validation("Спецификация создаётся для готовой продукции.")
    items = _items_from_payload(db, data.items)
    _validate_spec_items(db, items)
    spec = Specification(
        product_id=product.id,
        name=data.name or product.name,
        version=1,
        status=SpecStatus.ACTIVE.value,
        created_at=utcnow(),
    )
    db.add(spec)
    db.flush()
    for line in items:
        db.add(
            SpecificationItem(
                specification_id=spec.id,
                material_id=line["material_id"],
                qty_per_unit=line["qty_per_unit"],
            )
        )
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_CREATE", entity_type="specification",
        entity_id=spec.id, details={"name": spec.name, "version": spec.version},
    )
    return spec


def update_specification(db: Session, spec_id: int, data, *, user: User) -> Specification:
    """FR-04: изменение состава активной спецификации, использованной в
    проведенных документах, создаёт новую версию (старые документы хранят снимок)."""
    spec = get_specification(db, spec_id)
    if spec.status == SpecStatus.ARCHIVED.value and data.items:
        raise validation("Спецификация архивна — создайте новую версию.")
    new_items = _items_from_payload(db, data.items) if data.items is not None else None

    if new_items is not None and spec_in_use(db, spec.id):
        # новая версия: старая уходит в архив, состав копируется в новую
        old = spec
        old.status = SpecStatus.ARCHIVED.value
        new_spec = Specification(
            product_id=old.product_id,
            name=data.name or old.name,
            version=old.version + 1,
            status=SpecStatus.ACTIVE.value,
            created_at=utcnow(),
        )
        db.add(new_spec)
        db.flush()
        _validate_spec_items(db, new_items)
        for line in new_items:
            db.add(
                SpecificationItem(
                    specification_id=new_spec.id,
                    material_id=line["material_id"],
                    qty_per_unit=line["qty_per_unit"],
                )
            )
        db.flush()
        log_action(
            db, user_id=user.id, action="ENTITY_UPDATE", entity_type="specification",
            entity_id=new_spec.id,
            details={"new_version": new_spec.version, "from": old.version},
        )
        return new_spec

    if data.name is not None:
        spec.name = data.name
    if data.status is not None:
        spec.status = data.status
    if new_items is not None:
        _validate_spec_items(db, new_items)
        for old_item in spec_items(db, spec.id):
            db.delete(old_item)
        db.flush()
        for line in new_items:
            db.add(
                SpecificationItem(
                    specification_id=spec.id,
                    material_id=line["material_id"],
                    qty_per_unit=line["qty_per_unit"],
                )
            )
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="specification",
        entity_id=spec.id, details={"name": spec.name},
    )
    return spec


def create_new_version(db: Session, spec_id: int, *, user: User) -> Specification:
    """POST /specifications/{id}/new-version — явное создание следующей версии."""
    spec = get_specification(db, spec_id)
    old = spec
    old.status = SpecStatus.ARCHIVED.value
    new_spec = Specification(
        product_id=old.product_id,
        name=old.name,
        version=old.version + 1,
        status=SpecStatus.ACTIVE.value,
        created_at=utcnow(),
    )
    db.add(new_spec)
    db.flush()
    for item in spec_items(db, old.id):
        db.add(
            SpecificationItem(
                specification_id=new_spec.id,
                material_id=item.material_id,
                qty_per_unit=item.qty_per_unit,
            )
        )
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="specification",
        entity_id=new_spec.id, details={"new_version": new_spec.version, "from": old.version},
    )
    return new_spec


# --- Доступность (§8.1, FR-14, FR-30) ------------------------------------------

def requirements(db: Session, spec: Specification, qty: Decimal, warehouse_id: int) -> list[dict]:
    """Потребность: материал, норма на единицу, требуется, остаток, дефицит."""
    items = spec_items(db, spec.id)
    avg_map = _avg_cost_map(db, warehouse_id, {i.material_id for i in items})
    rows = []
    for item in items:
        nom = db.get(Nomenclature, item.material_id)
        balance = db.get(StockBalance, (warehouse_id, item.material_id))
        stock = balance.qty if balance else Decimal(0)
        required = (item.qty_per_unit * qty).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )  # §8.1: required = norm × qty, точность количества — 3 знака
        shortage = max(Decimal(0), required - stock)
        rows.append(
            {
                "material_id": item.material_id,
                "name": nom.name if nom else f"#{item.material_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "norm_qty": item.qty_per_unit,
                "required_qty": required,
                "stock": stock,
                "shortage": shortage,
                "avg_cost": avg_map.get(item.material_id, Decimal(0)),
            }
        )
    return rows


def max_producible(db: Session, spec: Specification, warehouse_id: int) -> Decimal:
    """max_producible = min(floor(stock_i / norm_i)) по всем материалам (§8.1)."""
    items = spec_items(db, spec.id)
    if not items:
        return Decimal(0)
    best: Decimal | None = None
    for item in items:
        balance = db.get(StockBalance, (warehouse_id, item.material_id))
        stock = balance.qty if balance else Decimal(0)
        possible = (stock / item.qty_per_unit).to_integral_value(rounding=ROUND_DOWN)
        best = possible if best is None else min(best, possible)
    return best or Decimal(0)


def availability_out(
    db: Session, spec: Specification, warehouse_id: int, *, user: User,
    qty: Decimal | None = None,
) -> dict:
    """Доступность сырья; деньги — только ролям с правом (BR-11)."""
    rows = requirements(db, spec, qty if qty is not None else Decimal(1), warehouse_id)
    see_cost = can_see_field(user.role, "production", "unit_cost")
    lines = []
    for row in rows:
        item = {
            "material_id": row["material_id"],
            "name": row["name"],
            "sku": row["sku"],
            "unit": row["unit"],
            "norm_qty": dec_qty(row["norm_qty"]),
            "stock": dec_qty(row["stock"]),
            "shortage": dec_qty(max(Decimal(0), row["shortage"])),
        }
        if qty is not None:
            item["required_qty"] = dec_qty(row["required_qty"])
        if see_cost:
            item["unit_cost"] = dec_cost(row["avg_cost"])
            item["amount"] = dec_money(row["required_qty"] * row["avg_cost"])
        lines.append(item)
    max_prod = max_producible(db, spec, warehouse_id)
    out = {
        "specification_id": spec.id,
        "warehouse_id": warehouse_id,
        "max_producible": dec_qty(max_prod),
        "qty": dec_qty(qty) if qty is not None else None,
        "can_produce": (all(r["shortage"] <= 0 for r in rows) if qty is not None else None),
        "lines": lines,
    }
    if see_cost and qty:
        material_cost = sum(
            (r["required_qty"] * r["avg_cost"] for r in rows), Decimal(0)
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        unit_cost = (material_cost / qty).quantize(AVG_QUANT, rounding=ROUND_HALF_UP)
        out["planned"] = {
            "material_cost": dec_money(material_cost),
            "unit_cost": dec_cost(unit_cost),
            "total_cost": dec_money(material_cost),
        }
    return out


# --- Выпуск продукции (FR-13..FR-18) --------------------------------------------

def _validate_production_data(
    db: Session, *, specification_id: int | None, qty: Decimal,
    source_warehouse_id: int | None, target_warehouse_id: int | None,
) -> Specification:
    if not specification_id:
        raise required_field("спецификацию")
    spec = get_specification(db, specification_id)
    if spec.status != SpecStatus.ACTIVE.value:
        raise validation("Спецификация не активна.")
    if qty <= 0:
        raise negative_qty()
    if not source_warehouse_id:
        raise required_field("склад списания")
    if not target_warehouse_id:
        raise required_field("склад приемки")
    source = db.get(Warehouse, source_warehouse_id)
    target = db.get(Warehouse, target_warehouse_id)
    if source is None:
        raise required_field("склад списания")
    if target is None:
        raise required_field("склад приемки")
    if source.id == target.id:
        raise validation("Склад списания и склад приемки должны различаться.")
    if source.type not in _CONSUME_TYPES:
        raise warehouse_type(source.name)  # BR-17
    if target.type != WarehouseType.FINISHED.value:
        raise warehouse_type(target.name)
    if not spec_items(db, spec.id):
        raise validation("Спецификация без состава не может быть проведена.")
    return spec


def _refresh_lines(db: Session, doc: Production, spec: Specification) -> None:
    """Строки-снимок норм и потребности (пересоздаются в черновике)."""
    for old in db.scalars(
        select(ProductionMaterialLine).where(ProductionMaterialLine.production_id == doc.id)
    ):
        db.delete(old)
    db.flush()
    rows = requirements(db, spec, doc.qty, doc.source_warehouse_id)
    for row in rows:
        db.add(
            ProductionMaterialLine(
                production_id=doc.id,
                material_id=row["material_id"],
                norm_qty=row["norm_qty"],
                required_qty=row["required_qty"],
                unit_cost=0,
                amount=0,
            )
        )
    db.flush()


def create_production(db: Session, data, *, user: User) -> Production:
    spec = _validate_production_data(
        db,
        specification_id=data.specification_id,
        qty=Decimal(data.qty),
        source_warehouse_id=data.source_warehouse_id,
        target_warehouse_id=data.target_warehouse_id,
    )
    product = db.get(Nomenclature, spec.product_id)
    doc = Production(
        number=next_number(db, DocType.PRODUCTION),
        doc_date=data.doc_date or date.today(),
        specification_id=spec.id,
        product_id=spec.product_id,
        qty=Decimal(data.qty),
        source_warehouse_id=data.source_warehouse_id,
        target_warehouse_id=data.target_warehouse_id,
        status=DocStatus.DRAFT.value,
        material_cost=0,
        unit_cost=0,
        total_cost=0,
        comment=data.comment,
        created_by=user.id,
        created_at=utcnow(),
        version=1,
    )
    db.add(doc)
    db.flush()
    _refresh_lines(db, doc, spec)
    log_action(
        db, user_id=user.id, action="DOC_CREATE", entity_type="production",
        entity_id=doc.id, details={"number": doc.number, "qty": dec_qty(doc.qty)},
    )
    return doc


def get_production(db: Session, production_id: int) -> Production:
    doc = db.get(Production, production_id)
    if doc is None:
        raise not_found("Выпуск")
    return doc


def update_production(db: Session, production_id: int, data, *, user: User) -> Production:
    doc = get_production(db, production_id)
    ensure_editable(doc)
    if data.version is not None and data.version != doc.version:
        raise concurrent_update()
    spec_id = data.specification_id if data.specification_id is not None else doc.specification_id
    qty = Decimal(data.qty) if data.qty is not None else doc.qty
    source_id = data.source_warehouse_id if data.source_warehouse_id is not None else doc.source_warehouse_id
    target_id = data.target_warehouse_id if data.target_warehouse_id is not None else doc.target_warehouse_id
    spec = _validate_production_data(
        db, specification_id=spec_id, qty=qty,
        source_warehouse_id=source_id, target_warehouse_id=target_id,
    )
    doc.specification_id = spec_id
    doc.qty = qty
    doc.source_warehouse_id = source_id
    doc.target_warehouse_id = target_id
    doc.product_id = spec.product_id
    if data.doc_date is not None:
        doc.doc_date = data.doc_date
    if data.comment is not None:
        doc.comment = data.comment
    _refresh_lines(db, doc, spec)
    doc.version += 1
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_UPDATE", entity_type="production",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def post_production(db: Session, production_id: int, *, user: User) -> Production:
    """Проведение выпуска (§10.7, §8.3): списание материалов, выпуск ГП,
    материальная себестоимость, снимок норм и цен (FR-17)."""
    doc = get_production(db, production_id)
    ensure_draft(doc)
    spec = _validate_production_data(
        db,
        specification_id=doc.specification_id,
        qty=doc.qty,
        source_warehouse_id=doc.source_warehouse_id,
        target_warehouse_id=doc.target_warehouse_id,
    )
    rows = requirements(db, spec, doc.qty, doc.source_warehouse_id)

    material_cost = sum(
        (r["required_qty"] * r["avg_cost"] for r in rows), Decimal(0)
    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    unit_output_cost = (material_cost / doc.qty).quantize(AVG_QUANT, rounding=ROUND_HALF_UP)

    drafts = [
        MovementDraft(
            warehouse_id=doc.source_warehouse_id,
            nomenclature_id=r["material_id"],
            qty_delta=-r["required_qty"],
            movement_type=MovementType.PRODUCTION_CONSUMPTION,
            unit_cost=None,  # фиксируется текущая средняя склада
            doc_line_id=None,
        )
        for r in rows
        if r["required_qty"] > 0
    ]
    drafts.append(
        MovementDraft(
            warehouse_id=doc.target_warehouse_id,
            nomenclature_id=doc.product_id,
            qty_delta=doc.qty,
            movement_type=MovementType.PRODUCTION_OUTPUT,
            unit_cost=unit_output_cost,
        )
    )
    apply_movements(
        db, doc_type=DocType.PRODUCTION, doc_id=doc.id, created_by=user.id, drafts=drafts
    )

    # снимок цен в строки (FR-17)
    lines = db.scalars(
        select(ProductionMaterialLine).where(ProductionMaterialLine.production_id == doc.id)
    ).all()
    avg_by_material = {r["material_id"]: r["avg_cost"] for r in rows}
    for line in lines:
        avg = avg_by_material.get(line.material_id, Decimal(0))
        line.unit_cost = avg.quantize(AVG_QUANT, rounding=ROUND_HALF_UP)
        line.amount = (line.required_qty * avg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    doc.material_cost = material_cost
    doc.unit_cost = unit_output_cost
    doc.total_cost = material_cost  # §8.3/D-02: только материалы
    mark_posted(doc)
    doc.version += 1

    # связанное задание канбана: «В работе» → «Выпущено»
    if doc.task_id:
        task = db.get(ProductionTask, doc.task_id)
        if task is not None and task.status == TaskStatus.IN_WORK.value:
            task.status = TaskStatus.RELEASED.value

    log_action(
        db, user_id=user.id, action="DOC_POST", entity_type="production",
        entity_id=doc.id,
        details={"number": doc.number, "qty": dec_qty(doc.qty),
                 "material_cost": dec_money(material_cost)},
    )
    return doc


def unpost_production(db: Session, production_id: int, *, user: User) -> Production:
    """Отмена проведения: обратные движения; отказ при отрицательном остатке (BR-07)."""
    doc = get_production(db, production_id)
    require_posted(doc)
    if doc.task_id:
        task = db.get(ProductionTask, doc.task_id)
        if task is not None and task.status == TaskStatus.SHIPPED.value:
            raise doc_status("по заданию проведена отгрузка — сначала отмените ее проведение")
    drafts = reverse_movements(db, DocType.PRODUCTION, doc.id)
    apply_movements(
        db,
        doc_type=DocType.PRODUCTION,
        doc_id=doc.id,
        created_by=user.id,
        drafts=drafts,
        shortage_error_builder=unpost_would_negative,
    )
    for line in db.scalars(
        select(ProductionMaterialLine).where(ProductionMaterialLine.production_id == doc.id)
    ):
        line.unit_cost = 0
        line.amount = 0
    doc.material_cost = 0
    doc.unit_cost = 0
    doc.total_cost = 0
    mark_unposted(doc)
    doc.version += 1

    if doc.task_id:
        task = db.get(ProductionTask, doc.task_id)
        if task is not None and task.status == TaskStatus.RELEASED.value:
            task.status = TaskStatus.IN_WORK.value

    log_action(
        db, user_id=user.id, action="DOC_UNPOST", entity_type="production",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def cancel_production(db: Session, production_id: int, *, user: User) -> Production:
    doc = get_production(db, production_id)
    ensure_editable(doc)
    if user.role != "ADMIN" and doc.created_by != user.id:
        raise forbidden()
    if doc.task_id:
        from ..models import ProductionTask
        from ..types import TaskStatus

        task = db.get(ProductionTask, doc.task_id)
        if task is not None and task.status == TaskStatus.IN_WORK.value:
            task.status = TaskStatus.READY.value
    doc.status = DocStatus.CANCELLED.value
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_CANCEL", entity_type="production",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


# --- Сериализация -------------------------------------------------------------

def production_out(db: Session, doc: Production, *, user: User) -> dict:
    spec = db.get(Specification, doc.specification_id)
    product = db.get(Nomenclature, doc.product_id)
    source = db.get(Warehouse, doc.source_warehouse_id)
    target = db.get(Warehouse, doc.target_warehouse_id)
    see_cost = can_see_field(user.role, "production", "unit_cost")
    see_amount = can_see_field(user.role, "production", "amount")
    lines_out = []
    for line in db.scalars(
        select(ProductionMaterialLine).where(ProductionMaterialLine.production_id == doc.id)
    ).all():
        nom = db.get(Nomenclature, line.material_id)
        item = {
            "id": line.id,
            "material_id": line.material_id,
            "name": nom.name if nom else f"#{line.material_id}",
            "sku": nom.sku if nom else "",
            "unit": nom.unit if nom else "шт",
            "norm_qty": dec_qty(line.norm_qty),
            "required_qty": dec_qty(line.required_qty),
        }
        if see_cost:
            item["unit_cost"] = dec_cost(line.unit_cost)
        if see_amount:
            item["amount"] = dec_money(line.amount)
        lines_out.append(item)
    out = {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date.isoformat(),
        "specification_id": doc.specification_id,
        "specification_name": f"{spec.name} v{spec.version}" if spec else None,
        "product_id": doc.product_id,
        "product_name": product.name if product else None,
        "qty": dec_qty(doc.qty),
        "source_warehouse_id": doc.source_warehouse_id,
        "source_warehouse_name": source.name if source else None,
        "target_warehouse_id": doc.target_warehouse_id,
        "target_warehouse_name": target.name if target else None,
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment,
        "posted_at": doc.posted_at.isoformat(timespec="seconds") if doc.posted_at else None,
        "version": doc.version,
        "task_id": doc.task_id,
        "lines": lines_out,
    }
    if see_cost:
        out["material_cost"] = dec_money(doc.material_cost)
        out["unit_cost"] = dec_cost(doc.unit_cost)
        out["total_cost"] = dec_money(doc.total_cost)
    return out


def list_productions(db: Session, *, user: User, status: str | None, q: str | None) -> list[dict]:
    stmt = select(Production).order_by(Production.id.desc())
    if status is not None:
        if status not in {s.value for s in DocStatus}:
            raise validation("Неизвестный статус документа.")
        stmt = stmt.where(Production.status == status)
    if q:
        stmt = stmt.where(Production.number.ilike(f"%{q}%"))
    docs = db.scalars(stmt).all()
    see_cost = can_see_field(user.role, "production", "total_cost")
    items = []
    for doc in docs:
        product = db.get(Nomenclature, doc.product_id)
        item = {
            "id": doc.id,
            "number": doc.number,
            "doc_date": doc.doc_date.isoformat(),
            "product_name": product.name if product else None,
            "qty": dec_qty(doc.qty),
            "status": doc.status,
            "status_ru": DOC_STATUS_RU[doc.status],
            "task_id": doc.task_id,
        }
        if see_cost:
            item["total_cost"] = dec_money(doc.total_cost)
        items.append(item)
    return items
