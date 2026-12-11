"""Склад: остатки и история движений (spec.md FR-23, FR-24, FR-27, §4.3).

Ограничение видимости складов по ролям: закупщик — материалы,
производственник — материалы и цех, продажник — готовая продукция.
Денежные поля (avg_cost/value, unit_cost/total_cost) вырезаются по allow-list.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..auth.permissions import can_see_field
from ..errors import forbidden, validation
from ..models import (
    Adjustment,
    Nomenclature,
    Production,
    Receipt,
    Shipment,
    StockBalance,
    StockMovement,
    StockRule,
    Transfer,
    User,
    Warehouse,
)
from ..types import DocType, Role, WarehouseType
from ..serialize import dec_cost, dec_money, dec_qty

MONEY_QUANT = Decimal("0.01")

ROLE_WAREHOUSE_SCOPES: dict[str, set[str]] = {
    Role.ADMIN.value: {WarehouseType.MATERIALS.value, WarehouseType.WORKSHOP.value,
                       WarehouseType.FINISHED.value},
    Role.STOREKEEPER.value: {WarehouseType.MATERIALS.value, WarehouseType.WORKSHOP.value,
                             WarehouseType.FINISHED.value},
    Role.DIRECTOR.value: {WarehouseType.MATERIALS.value, WarehouseType.WORKSHOP.value,
                          WarehouseType.FINISHED.value},
    Role.PURCHASER.value: {WarehouseType.MATERIALS.value},
    Role.PRODUCTION.value: {WarehouseType.MATERIALS.value, WarehouseType.WORKSHOP.value},
    Role.SALES.value: {WarehouseType.FINISHED.value},
}

DOC_MODELS = {
    DocType.RECEIPT: Receipt,
    DocType.PRODUCTION: Production,
    DocType.SHIPMENT: Shipment,
    DocType.TRANSFER: Transfer,
    DocType.ADJUSTMENT: Adjustment,
}


def _scope(user: User, type_: str | None, warehouse_id: int | None, db: Session) -> set[int]:
    """Разрешённые id складов; нарушение scope — 403 (AC-08, §4.3)."""
    allowed_types = ROLE_WAREHOUSE_SCOPES.get(user.role, set())
    if type_ is not None:
        if type_ not in {t.value for t in WarehouseType}:
            raise validation("Неизвестный тип склада.")
        if type_ not in allowed_types:
            raise forbidden()
        allowed_types = {type_}
    if warehouse_id is not None:
        wh = db.get(Warehouse, warehouse_id)
        if wh is None:
            return set()
        if wh.type not in allowed_types:
            raise forbidden()
        return {wh.id}
    return set(
        db.scalars(select(Warehouse.id).where(Warehouse.type.in_(allowed_types))).all()
    )


def list_stock(
    db: Session,
    *,
    user: User,
    warehouse_id: int | None,
    type_: str | None,
    q: str | None,
) -> list[dict]:
    allowed_wh_ids = _scope(user, type_, warehouse_id, db)
    stmt = (
        select(StockBalance, Nomenclature, Warehouse)
        .join(Nomenclature, Nomenclature.id == StockBalance.nomenclature_id)
        .join(Warehouse, Warehouse.id == StockBalance.warehouse_id)
        .where(StockBalance.warehouse_id.in_(allowed_wh_ids))
    )
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Nomenclature.name.ilike(like), Nomenclature.sku.ilike(like)))
    rows = db.execute(stmt.order_by(Warehouse.id, Nomenclature.name)).all()
    rules = {
        (r.nomenclature_id, r.warehouse_id): r.min_qty
        for r in db.scalars(select(StockRule)).all()
    }
    see_cost = can_see_field(user.role, "stock", "avg_cost")
    see_value = can_see_field(user.role, "stock", "value")
    result = []
    for balance, nom, wh in rows:
        min_qty = rules.get((nom.id, wh.id), Decimal(0))
        row = {
            "warehouse_id": wh.id,
            "warehouse": wh.name,
            "warehouse_type": wh.type,
            "nomenclature_id": nom.id,
            "name": nom.name,
            "sku": nom.sku,
            "unit": nom.unit,
            "type": nom.type,
            "qty": dec_qty(balance.qty),
            "min_qty": dec_qty(min_qty),
            "is_below_min": balance.qty < min_qty,
        }
        if see_cost:
            row["avg_cost"] = dec_cost(balance.avg_cost)
        if see_value:
            value = (balance.qty * balance.avg_cost).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            row["value"] = dec_money(value)
        result.append(row)
    return result


def stock_value(db: Session) -> dict:
    """Стоимость складов (FR-27, §8.5): по складам и итог в деньгах."""
    rows = db.execute(
        select(StockBalance, Warehouse)
        .join(Warehouse, Warehouse.id == StockBalance.warehouse_id)
    ).all()
    by_warehouse: dict[str, Decimal] = {}
    by_type: dict[str, Decimal] = {WarehouseType.MATERIALS.value: Decimal(0),
                                   WarehouseType.WORKSHOP.value: Decimal(0),
                                   WarehouseType.FINISHED.value: Decimal(0)}
    total = Decimal(0)
    for balance, wh in rows:
        value = (balance.qty * balance.avg_cost).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        by_warehouse[wh.name] = by_warehouse.get(wh.name, Decimal(0)) + value
        by_type[wh.type] = by_type.get(wh.type, Decimal(0)) + value
        total += value
    return {
        "by_warehouse": {name: dec_money(v) for name, v in sorted(by_warehouse.items())},
        "materials": dec_money(by_type[WarehouseType.MATERIALS.value]),
        "workshop": dec_money(by_type[WarehouseType.WORKSHOP.value]),
        "finished": dec_money(by_type[WarehouseType.FINISHED.value]),
        "total": dec_money(total),
    }


def _doc_numbers(db: Session, movements: list[StockMovement]) -> dict[tuple[str, int], str]:
    """Номера документов для строк движений (кэш по (doc_type, doc_id))."""
    ids_by_type: dict[str, set[int]] = {}
    for m in movements:
        if m.doc_id is not None and m.doc_type in DOC_MODELS:
            ids_by_type.setdefault(m.doc_type, set()).add(m.doc_id)
    result: dict[tuple[str, int], str] = {}
    for doc_type, ids in ids_by_type.items():
        model = DOC_MODELS[doc_type]
        rows = db.execute(select(model.id, model.number).where(model.id.in_(ids))).all()
        for doc_id, number in rows:
            result[(doc_type, doc_id)] = number
    return result


def list_movements(
    db: Session,
    *,
    user: User,
    nomenclature_id: int | None,
    warehouse_id: int | None,
    doc_type: str | None,
    limit: int,
    offset: int,
) -> list[dict]:
    allowed_wh_ids = _scope(user, None, warehouse_id, db)
    stmt = (
        select(StockMovement, Nomenclature, Warehouse)
        .join(Nomenclature, Nomenclature.id == StockMovement.nomenclature_id)
        .join(Warehouse, Warehouse.id == StockMovement.warehouse_id)
        .where(StockMovement.warehouse_id.in_(allowed_wh_ids))
    )
    if nomenclature_id is not None:
        stmt = stmt.where(StockMovement.nomenclature_id == nomenclature_id)
    if warehouse_id is not None:
        stmt = stmt.where(StockMovement.warehouse_id == warehouse_id)
    if doc_type is not None:
        stmt = stmt.where(StockMovement.doc_type == doc_type)
    stmt = stmt.order_by(StockMovement.created_at.desc(), StockMovement.id.desc())
    rows = db.execute(stmt.limit(limit).offset(offset)).all()
    numbers = _doc_numbers(db, [r[0] for r in rows])
    see_cost = can_see_field(user.role, "movement", "unit_cost")
    see_total = can_see_field(user.role, "movement", "total_cost")
    result = []
    for movement, nom, wh in rows:
        row = {
            "id": movement.id,
            "created_at": movement.created_at.isoformat(timespec="seconds"),
            "movement_type": movement.movement_type,
            "doc_type": movement.doc_type,
            "doc_id": movement.doc_id,
            "doc_number": numbers.get((movement.doc_type, movement.doc_id))
            if movement.doc_id is not None
            else ("Ввод остатков" if movement.doc_type == DocType.OPENING else None),
            "warehouse": wh.name,
            "nomenclature": nom.name,
            "sku": nom.sku,
            "unit": nom.unit,
            "qty_delta": dec_qty(movement.qty_delta),
            "reversal_of_id": movement.reversal_of_id,
        }
        if see_cost:
            row["unit_cost"] = dec_cost(movement.unit_cost)
        if see_total:
            row["total_cost"] = dec_money(movement.total_cost)
        result.append(row)
    return result
