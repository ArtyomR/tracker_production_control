"""Рабочие места: дашборды ролей (spec.md §6.6, FR-28..FR-32, §8.5/§8.6).

Каждый ответ формируется с учетом роли (FR-33): деньги — по allow-list,
у производственника — никаких сумм, у кладовщика — только количества отгрузок.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth.permissions import can_see_field
from ..models import (
    Counterparty,
    Nomenclature,
    ProductionTask,
    Receipt,
    Shipment,
    ShipmentLine,
    StockBalance,
    StockRule,
    Warehouse,
)
from ..serialize import dec_money, dec_qty
from ..types import DocStatus, TaskStatus, WarehouseType
from ..warehouse.service import stock_value

MONEY_QUANT = Decimal("0.01")


def _below_min(db: Session, allowed_types: set[str]) -> list[dict]:
    rows = db.execute(
        select(StockBalance, Nomenclature, Warehouse, StockRule.min_qty)
        .join(Nomenclature, Nomenclature.id == StockBalance.nomenclature_id)
        .join(Warehouse, Warehouse.id == StockBalance.warehouse_id)
        .join(StockRule, (StockRule.nomenclature_id == StockBalance.nomenclature_id)
              & (StockRule.warehouse_id == StockBalance.warehouse_id))
        .where(Warehouse.type.in_(allowed_types))
    ).all()
    items = []
    for balance, nom, wh, min_qty in rows:
        if balance.qty < min_qty:
            items.append(
                {
                    "nomenclature_id": nom.id,
                    "name": nom.name,
                    "sku": nom.sku,
                    "unit": nom.unit,
                    "warehouse_id": wh.id,
                    "warehouse": wh.name,
                    "qty": dec_qty(balance.qty),
                    "min_qty": dec_qty(min_qty),
                    "shortage": dec_qty(min_qty - balance.qty),
                }
            )
    return items


def dashboard_purchaser(db: Session, *, user) -> dict:
    """FR-28: материалы ниже минимума, последние закупки, топ поставщиков."""
    below = _below_min(db, {WarehouseType.MATERIALS.value})
    recent = db.scalars(
        select(Receipt)
        .where(Receipt.status == DocStatus.POSTED.value)
        .order_by(Receipt.id.desc())
        .limit(5)
    ).all()
    suppliers = {c.id: c.name for c in db.scalars(select(Counterparty)).all()}
    recent_out = [
        {
            "id": r.id,
            "number": r.number,
            "doc_date": r.doc_date.isoformat(),
            "supplier_name": suppliers.get(r.supplier_id),
            "total_amount": dec_money(r.total_amount),
        }
        for r in recent
    ]
    tops = db.execute(
        select(Receipt.supplier_id, func.sum(Receipt.total_amount))
        .where(Receipt.status == DocStatus.POSTED.value)
        .group_by(Receipt.supplier_id)
        .order_by(func.sum(Receipt.total_amount).desc())
        .limit(5)
    ).all()
    top_out = [
        {"supplier_id": sid, "supplier_name": suppliers.get(sid), "total": dec_money(total)}
        for sid, total in tops
    ]
    return {"below_min": below, "recent_purchases": recent_out, "top_suppliers": top_out}


def dashboard_storekeeper(db: Session, *, user) -> dict:
    """FR-29: задачи на сегодня — приемка черновиков поступлений и подтверждение
    отгрузок (без денежных полей: §4.3)."""
    drafts_receipts = db.scalars(
        select(Receipt)
        .where(Receipt.status == DocStatus.DRAFT.value)
        .order_by(Receipt.id.desc())
        .limit(20)
    ).all()
    drafts_shipments = db.scalars(
        select(Shipment)
        .where(Shipment.status == DocStatus.DRAFT.value)
        .order_by(Shipment.id.desc())
        .limit(20)
    ).all()
    parties = {c.id: c.name for c in db.scalars(select(Counterparty)).all()}
    return {
        "receipts_to_accept": [
            {"id": r.id, "number": r.number, "doc_date": r.doc_date.isoformat(),
             "supplier_name": parties.get(r.supplier_id)}
            for r in drafts_receipts
        ],
        "shipments_to_confirm": [
            {"id": s.id, "number": s.number, "doc_date": s.doc_date.isoformat(),
             "customer_name": parties.get(s.customer_id)}
            for s in drafts_shipments
        ],
    }


def dashboard_production(db: Session, *, user) -> dict:
    """FR-30: спецификации с индикатором, максимальный выпуск; без денег (BR-11)."""
    from ..production import service as production_service

    specs = db.scalars(
        select(Nomenclature).where(Nomenclature.type == "PRODUCT")
    ).all()
    wh = db.scalars(
        select(Warehouse).where(Warehouse.type == WarehouseType.MATERIALS.value)
    ).first()
    spec_items = []
    if wh is not None:
        from ..models import Specification

        for product in specs:
            spec = db.scalars(
                select(Specification)
                .where(Specification.product_id == product.id,
                       Specification.status == "ACTIVE")
            ).first()
            if spec is None:
                continue
            max_prod = production_service.max_producible(db, spec, wh.id)
            spec_items.append(
                {
                    "specification_id": spec.id,
                    "product_name": product.name,
                    "version": spec.version,
                    "max_producible": dec_qty(max_prod),
                    "available": max_prod > 0,
                }
            )
    counts = dict(
        db.execute(
            select(ProductionTask.status, func.count())
            .group_by(ProductionTask.status)
        ).all()
    )
    kanban_counts = {
        status.value: int(counts.get(status.value, 0)) for status in TaskStatus
    }
    return {"specifications": spec_items, "kanban_counts": kanban_counts}


def dashboard_sales(db: Session, *, user) -> dict:
    """FR-31: остатки ГП (количество), последние отгрузки (продажник видит выручку)."""
    rows = db.execute(
        select(StockBalance, Nomenclature, Warehouse)
        .join(Nomenclature, Nomenclature.id == StockBalance.nomenclature_id)
        .join(Warehouse, Warehouse.id == StockBalance.warehouse_id)
        .where(Warehouse.type == WarehouseType.FINISHED.value)
    ).all()
    products = [
        {
            "name": nom.name,
            "sku": nom.sku,
            "unit": nom.unit,
            "qty": dec_qty(b.qty),
        }
        for b, nom, wh in rows
    ]
    recent = db.scalars(
        select(Shipment)
        .where(Shipment.status == DocStatus.POSTED.value)
        .order_by(Shipment.id.desc())
        .limit(5)
    ).all()
    parties = {c.id: c.name for c in db.scalars(select(Counterparty)).all()}
    see_revenue = can_see_field(user.role, "shipment", "total_revenue")
    recent_out = []
    for s in recent:
        item = {
            "id": s.id,
            "number": s.number,
            "doc_date": s.doc_date.isoformat(),
            "customer_name": parties.get(s.customer_id),
        }
        if see_revenue:
            item["total_revenue"] = dec_money(s.total_revenue)
        recent_out.append(item)
    return {"product_stock": products, "recent_shipments": recent_out}


def dashboard_director(db: Session, *, user, month: str | None = None) -> dict:
    """FR-32/§8.5: стоимость складов, продажи за месяц, маржа, топ-товары/покупатели."""
    if month is None:
        today = date.today()
        month = f"{today.year:04d}-{today.month:02d}"
    try:
        year_str, mon_str = month.split("-")
        year, mon = int(year_str), int(mon_str)
        if not 1 <= mon <= 12:
            raise ValueError
    except ValueError:
        month = f"{date.today().year:04d}-{date.today().month:02d}"
        year_str, mon_str = month.split("-")
        year, mon = int(year_str), int(mon_str)
    start = date(year, mon, 1)
    end = date(year + (mon == 12), (mon % 12) + 1, 1)

    stock = stock_value(db)
    shipments = db.scalars(
        select(Shipment).where(
            Shipment.status == DocStatus.POSTED.value,
            Shipment.doc_date >= start,
            Shipment.doc_date < end,
        )
    ).all()
    month_sales = sum((s.total_revenue for s in shipments), Decimal(0))
    month_cost = sum((s.total_cost for s in shipments), Decimal(0))
    margin = month_sales - month_cost
    margin_pct = (margin / month_sales * 100) if month_sales > 0 else Decimal(0)

    # топ-товары и топ-покупатели (по строкам проведенных отгрузок месяца)
    product_qty: dict[int, Decimal] = {}
    product_revenue: dict[int, Decimal] = {}
    customer_revenue: dict[int, Decimal] = {}
    shipment_ids = [s.id for s in shipments]
    lines = (
        db.scalars(
            select(ShipmentLine).where(ShipmentLine.shipment_id.in_(shipment_ids or [0]))
        ).all()
    )
    for line in lines:
        product_qty[line.product_id] = product_qty.get(line.product_id, Decimal(0)) + line.qty
        product_revenue[line.product_id] = (
            product_revenue.get(line.product_id, Decimal(0)) + line.amount
        )
    for s in shipments:
        customer_revenue[s.customer_id] = (
            customer_revenue.get(s.customer_id, Decimal(0)) + s.total_revenue
        )
    nomens = {n.id: n for n in db.scalars(select(Nomenclature)).all()}
    parties = {c.id: c for c in db.scalars(select(Counterparty)).all()}
    top_products = sorted(product_revenue.items(), key=lambda kv: kv[1], reverse=True)[:5]
    top_customers = sorted(customer_revenue.items(), key=lambda kv: kv[1], reverse=True)[:5]

    return {
        "month": month,
        "stock": stock,
        "month_sales": dec_money(month_sales),
        "month_cost": dec_money(month_cost),
        "month_margin": dec_money(margin),
        "margin_pct": format(margin_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"),
        "top_products": [
            {
                "name": nomens[pid].name if pid in nomens else f"#{pid}",
                "qty": dec_qty(product_qty.get(pid, Decimal(0))),
                "revenue": dec_money(rev),
            }
            for pid, rev in top_products
        ],
        "top_customers": [
            {
                "name": parties[cid].name if cid in parties else f"#{cid}",
                "revenue": dec_money(rev),
            }
            for cid, rev in top_customers
        ],
    }
