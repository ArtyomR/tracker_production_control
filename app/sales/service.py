"""Сервис отгрузок (spec.md FR-19..FR-22, BR-04/05/16/17, §8.4).

Проведение: списание ГП по текущей средней (SHIPMENT), выручка/себестоимость/
маржа; задание канбана получает SHIPPED при полной отгрузке (FR-36) — независимо
от того, создана отгрузка из карточки или в разделе продаж.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..auth.permissions import can_see_field
from ..errors import (
    concurrent_update,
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
    Counterparty,
    Nomenclature,
    Shipment,
    ShipmentLine,
    User,
    Warehouse,
)
from ..numbering import next_number
from ..posting import ensure_draft, ensure_editable, mark_posted, mark_unposted, require_posted
from ..production import kanban
from ..serialize import dec_cost, dec_money, dec_qty
from ..types import (
    DOC_STATUS_RU,
    DocStatus,
    DocType,
    MovementType,
    NomenclatureType,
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


def _parse_qty(value: str) -> Decimal:
    d = Decimal(value)
    if d <= 0:
        raise negative_qty()
    return d


def _parse_price(value: str) -> Decimal:
    d = Decimal(value)
    if d <= 0:
        raise validation("Цена продажи должна быть больше нуля.")  # BR-04
    return d


def validate_shipment_data(
    db: Session,
    *,
    customer_id: int | None,
    warehouse_id: int | None,
    lines: Sequence[dict],
) -> None:
    if not customer_id:
        raise required_field("покупателя")
    customer = db.get(Counterparty, customer_id)
    if customer is None or not customer.is_customer:
        raise required_field("покупателя")
    if not warehouse_id:
        raise required_field("склад отгрузки")
    wh = db.get(Warehouse, warehouse_id)
    if wh is None:
        raise required_field("склад отгрузки")
    if wh.type != WarehouseType.FINISHED.value:
        raise warehouse_type(wh.name)  # BR-17
    if not lines:
        raise required_field("строку табличной части")
    seen: set[int] = set()
    for line in lines:
        nom = db.get(Nomenclature, line["product_id"])
        if nom is None:
            raise not_found("Номенклатура")
        if nom.type != NomenclatureType.PRODUCT.value:
            raise validation(f"«{nom.name}» не является готовой продукцией.")
        if nom.id in seen:
            raise duplicate_line(nom.name)
        seen.add(nom.id)


def _lines_from_payload(db: Session, payload_lines) -> list[dict]:
    return [
        {
            "product_id": l.product_id,
            "qty": _parse_qty(l.qty),
            "price": _parse_price(l.price),
        }
        for l in payload_lines
    ]


def create_shipment(db: Session, data, *, user: User) -> Shipment:
    lines = _lines_from_payload(db, data.lines)
    validate_shipment_data(
        db, customer_id=data.customer_id, warehouse_id=data.warehouse_id, lines=lines
    )
    doc = Shipment(
        number=next_number(db, DocType.SHIPMENT),
        doc_date=data.doc_date or date.today(),
        customer_id=data.customer_id,
        warehouse_id=data.warehouse_id,
        status=DocStatus.DRAFT.value,
        total_revenue=0,
        total_cost=0,
        margin=0,
        comment=data.comment,
        created_by=user.id,
        created_at=utcnow(),
        version=1,
        task_id=data.task_id,
    )
    db.add(doc)
    db.flush()
    for line in lines:
        db.add(
            ShipmentLine(
                shipment_id=doc.id,
                product_id=line["product_id"],
                qty=line["qty"],
                price=line["price"],
                amount=(line["qty"] * line["price"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                unit_cost=0,
                cost_amount=0,
            )
        )
    _recalc_revenue(db, doc)
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_CREATE", entity_type="shipment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def _recalc_revenue(db: Session, doc: Shipment) -> None:
    total = Decimal(0)
    for line in db.scalars(select(ShipmentLine).where(ShipmentLine.shipment_id == doc.id)):
        total += line.amount
    doc.total_revenue = total.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def get_shipment(db: Session, shipment_id: int) -> Shipment:
    doc = db.get(Shipment, shipment_id)
    if doc is None:
        raise not_found("Отгрузка")
    return doc


def update_shipment(db: Session, shipment_id: int, data, *, user: User) -> Shipment:
    doc = get_shipment(db, shipment_id)
    ensure_editable(doc)
    if data.version is not None and data.version != doc.version:
        raise concurrent_update()
    customer_id = data.customer_id if data.customer_id is not None else doc.customer_id
    warehouse_id = data.warehouse_id if data.warehouse_id is not None else doc.warehouse_id
    lines = _lines_from_payload(db, data.lines) if data.lines is not None else [
        {"product_id": l.product_id, "qty": l.qty, "price": l.price}
        for l in db.scalars(select(ShipmentLine).where(ShipmentLine.shipment_id == doc.id))
    ]
    validate_shipment_data(db, customer_id=customer_id, warehouse_id=warehouse_id, lines=lines)
    doc.customer_id = customer_id
    doc.warehouse_id = warehouse_id
    if data.doc_date is not None:
        doc.doc_date = data.doc_date
    if data.comment is not None:
        doc.comment = data.comment
    for old in db.scalars(select(ShipmentLine).where(ShipmentLine.shipment_id == doc.id)):
        db.delete(old)
    db.flush()
    for line in lines:
        db.add(
            ShipmentLine(
                shipment_id=doc.id,
                product_id=line["product_id"],
                qty=line["qty"],
                price=line["price"],
                amount=(line["qty"] * line["price"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                unit_cost=0,
                cost_amount=0,
            )
        )
    _recalc_revenue(db, doc)
    doc.version += 1
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_UPDATE", entity_type="shipment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def post_shipment(db: Session, shipment_id: int, *, user: User) -> Shipment:
    """Проведение отгрузки (§8.4): списание ГП по средней, выручка, себестоимость, маржа."""
    doc = get_shipment(db, shipment_id)
    ensure_draft(doc)
    lines = db.scalars(select(ShipmentLine).where(ShipmentLine.shipment_id == doc.id)).all()
    validate_shipment_data(
        db,
        customer_id=doc.customer_id,
        warehouse_id=doc.warehouse_id,
        lines=[{"product_id": l.product_id, "qty": l.qty, "price": l.price} for l in lines],
    )
    drafts = [
        MovementDraft(
            warehouse_id=doc.warehouse_id,
            nomenclature_id=l.product_id,
            qty_delta=-l.qty,
            movement_type=MovementType.SHIPMENT,
            unit_cost=None,  # текущая средняя склада на момент проведения (BR-15)
            doc_line_id=l.id,
        )
        for l in lines
    ]
    movements = apply_movements(
        db, doc_type=DocType.SHIPMENT, doc_id=doc.id, created_by=user.id, drafts=drafts
    )
    # фиксируем себестоимость строк по фактическим движениям
    movement_by_line = {m.doc_line_id: m for m in movements}
    total_cost = Decimal(0)
    total_revenue = Decimal(0)
    for line in lines:
        movement = movement_by_line.get(line.id)
        unit_cost = movement.unit_cost if movement else Decimal(0)
        cost_amount = (line.qty * unit_cost).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        line.unit_cost = unit_cost.quantize(AVG_QUANT, rounding=ROUND_HALF_UP)
        line.cost_amount = cost_amount
        total_cost += cost_amount
        total_revenue += line.amount
    margin = (total_revenue - total_cost).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    doc.total_cost = total_cost.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    doc.total_revenue = total_revenue.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    doc.margin = margin
    mark_posted(doc)
    doc.version += 1

    # канбан: полная отгрузка задания → SHIPPED (FR-36); частичная остаётся в «Выпущено»
    kanban.sync_shipped_tasks(db, {line.product_id for line in lines})

    log_action(
        db, user_id=user.id, action="DOC_POST", entity_type="shipment",
        entity_id=doc.id,
        details={"number": doc.number, "revenue": dec_money(doc.total_revenue)},
    )
    return doc


def unpost_shipment(db: Session, shipment_id: int, *, user: User) -> Shipment:
    """Отмена проведения (AC-13): ГП возвращается, задание пересчитывается."""
    doc = get_shipment(db, shipment_id)
    require_posted(doc)
    drafts = reverse_movements(db, DocType.SHIPMENT, doc.id)
    apply_movements(
        db,
        doc_type=DocType.SHIPMENT,
        doc_id=doc.id,
        created_by=user.id,
        drafts=drafts,
        shortage_error_builder=unpost_would_negative,
    )
    lines = db.scalars(select(ShipmentLine).where(ShipmentLine.shipment_id == doc.id)).all()
    for line in lines:
        line.unit_cost = 0
        line.cost_amount = 0
    doc.total_cost = 0
    doc.margin = 0
    mark_unposted(doc)
    doc.version += 1

    # задание, переставшее быть полностью отгруженным, возвращается в «Выпущено»
    kanban.sync_shipped_tasks(db, {line.product_id for line in lines})

    log_action(
        db, user_id=user.id, action="DOC_UNPOST", entity_type="shipment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def cancel_shipment(db: Session, shipment_id: int, *, user: User) -> Shipment:
    doc = get_shipment(db, shipment_id)
    ensure_editable(doc)
    if user.role != "ADMIN" and doc.created_by != user.id:
        raise forbidden()
    doc.status = DocStatus.CANCELLED.value
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_CANCEL", entity_type="shipment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


# --- Сериализация по ролям (§4.3, BR-09) ---------------------------------------

def shipment_out(db: Session, doc: Shipment, *, user: User) -> dict:
    customer = db.get(Counterparty, doc.customer_id)
    wh = db.get(Warehouse, doc.warehouse_id)
    see_price = can_see_field(user.role, "shipment", "price")
    see_cost = can_see_field(user.role, "shipment", "unit_cost")
    see_margin = can_see_field(user.role, "shipment", "margin")
    lines_out = []
    for line in db.scalars(select(ShipmentLine).where(ShipmentLine.shipment_id == doc.id)).all():
        nom = db.get(Nomenclature, line.product_id)
        item = {
            "id": line.id,
            "product_id": line.product_id,
            "name": nom.name if nom else f"#{line.product_id}",
            "sku": nom.sku if nom else "",
            "unit": nom.unit if nom else "шт",
            "qty": dec_qty(line.qty),
        }
        if see_price:
            item["price"] = dec_money(line.price)
            item["amount"] = dec_money(line.amount)
        if see_cost:
            item["unit_cost"] = dec_cost(line.unit_cost)
            item["cost_amount"] = dec_money(line.cost_amount)
        lines_out.append(item)
    out = {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date.isoformat(),
        "customer_id": doc.customer_id,
        "customer_name": customer.name if customer else None,
        "warehouse_id": doc.warehouse_id,
        "warehouse_name": wh.name if wh else None,
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment,
        "posted_at": doc.posted_at.isoformat(timespec="seconds") if doc.posted_at else None,
        "version": doc.version,
        "task_id": doc.task_id,
        "lines": lines_out,
    }
    if see_price:
        out["total_revenue"] = dec_money(doc.total_revenue)
    if see_margin:
        out["total_cost"] = dec_money(doc.total_cost)
        out["margin"] = dec_money(doc.margin)
        margin_pct = (
            (doc.margin / doc.total_revenue * 100) if doc.total_revenue > 0 else Decimal(0)
        )
        out["margin_pct"] = format(
            margin_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"
        )
    return out


def list_shipments(db: Session, *, user: User, status: str | None, q: str | None) -> list[dict]:
    stmt = select(Shipment).order_by(Shipment.id.desc())
    if status is not None:
        if status not in {s.value for s in DocStatus}:
            raise validation("Неизвестный статус документа.")
        stmt = stmt.where(Shipment.status == status)
    if q:
        stmt = stmt.where(Shipment.number.ilike(f"%{q}%"))
    docs = db.scalars(stmt).all()
    see_revenue = can_see_field(user.role, "shipment", "total_revenue")
    customers = {
        c.id: c.name
        for c in db.scalars(
            select(Counterparty).where(
                Counterparty.id.in_({d.customer_id for d in docs} or {0})
            )
        )
    }
    items = []
    for doc in docs:
        item = {
            "id": doc.id,
            "number": doc.number,
            "doc_date": doc.doc_date.isoformat(),
            "customer_id": doc.customer_id,
            "customer_name": customers.get(doc.customer_id),
            "status": doc.status,
            "status_ru": DOC_STATUS_RU[doc.status],
            "task_id": doc.task_id,
            "created_by": doc.created_by,
        }
        if see_revenue:
            item["total_revenue"] = dec_money(doc.total_revenue)
        items.append(item)
    return items
