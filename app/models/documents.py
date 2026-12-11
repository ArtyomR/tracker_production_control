"""Документы: поступления, выпуски, отгрузки, перемещения, инвентаризация
(spec.md §9.2). Статусы: DRAFT → POSTED → DRAFT (отмена, только админ);
DRAFT → CANCELLED (§9.4). version — защита от конкурентного изменения.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from . import Base
from ..types import avg_cost_type, money_type, qty_type

_DRAFT_CHECK = "status IN ('DRAFT','POSTED','CANCELLED')"


class Receipt(Base):
    __tablename__ = "receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    doc_date: Mapped[date] = mapped_column(Date, nullable=False)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("counterparties.id"), nullable=False)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    total_amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __table_args__ = (CheckConstraint(_DRAFT_CHECK, name="ck_receipts_status"),)


class ReceiptLine(Base):
    __tablename__ = "receipt_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("receipts.id"), nullable=False)
    material_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    price: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("receipt_id", "material_id", name="uq_receipt_line_pair"),
        CheckConstraint("qty > 0", name="ck_receipt_line_qty"),
        CheckConstraint("price >= 0", name="ck_receipt_line_price"),
    )


class Production(Base):
    __tablename__ = "productions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    doc_date: Mapped[date] = mapped_column(Date, nullable=False)
    specification_id: Mapped[int] = mapped_column(ForeignKey("specifications.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    source_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    target_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    material_cost: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    unit_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    total_cost: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_tasks.id"), nullable=True
    )  # связь с канбаном (FR-36)

    __table_args__ = (
        CheckConstraint(_DRAFT_CHECK, name="ck_productions_status"),
        CheckConstraint("qty > 0", name="ck_productions_qty"),
        CheckConstraint(
            "source_warehouse_id <> target_warehouse_id", name="ck_productions_warehouses"
        ),
    )


class ProductionMaterialLine(Base):
    """Снимок норм, потребности, цен и сумм на момент проведения (FR-17)."""

    __tablename__ = "production_material_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    production_id: Mapped[int] = mapped_column(ForeignKey("productions.id"), nullable=False)
    material_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    norm_qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    required_qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    unit_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("production_id", "material_id", name="uq_prod_line_pair"),
    )


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    doc_date: Mapped[date] = mapped_column(Date, nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("counterparties.id"), nullable=False)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    total_revenue: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    total_cost: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    margin: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("production_tasks.id"), nullable=True
    )  # связь с канбаном (FR-36, частичная отгрузка)

    __table_args__ = (CheckConstraint(_DRAFT_CHECK, name="ck_shipments_status"),)


class ShipmentLine(Base):
    __tablename__ = "shipment_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    price: Mapped[object] = mapped_column(money_type(), nullable=False)
    amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    unit_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    cost_amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("shipment_id", "product_id", name="uq_shipment_line_pair"),
        CheckConstraint("qty > 0", name="ck_shipment_line_qty"),
        CheckConstraint("price > 0", name="ck_shipment_line_price"),
    )


class Transfer(Base):
    __tablename__ = "transfers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    doc_date: Mapped[date] = mapped_column(Date, nullable=False)
    from_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    to_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __table_args__ = (
        CheckConstraint(_DRAFT_CHECK, name="ck_transfers_status"),
        CheckConstraint("from_warehouse_id <> to_warehouse_id", name="ck_transfers_warehouses"),
    )


class TransferLine(Base):
    __tablename__ = "transfer_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("transfers.id"), nullable=False)
    nomenclature_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    unit_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("transfer_id", "nomenclature_id", name="uq_transfer_line_pair"),
        CheckConstraint("qty > 0", name="ck_transfer_line_qty"),
    )


class Adjustment(Base):
    """Инвентаризация / корректировка остатков (FR-26)."""

    __tablename__ = "adjustments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)
    doc_date: Mapped[date] = mapped_column(Date, nullable=False)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __table_args__ = (CheckConstraint(_DRAFT_CHECK, name="ck_adjustments_status"),)


class AdjustmentLine(Base):
    __tablename__ = "adjustment_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    adjustment_id: Mapped[int] = mapped_column(ForeignKey("adjustments.id"), nullable=False)
    nomenclature_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    book_qty: Mapped[object] = mapped_column(qty_type(), nullable=False, default=0)
    fact_qty: Mapped[object] = mapped_column(qty_type(), nullable=False, default=0)
    diff_qty: Mapped[object] = mapped_column(qty_type(), nullable=False, default=0)
    unit_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    amount: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("adjustment_id", "nomenclature_id", name="uq_adjustment_line_pair"),
        CheckConstraint("fact_qty >= 0", name="ck_adjustment_line_fact"),  # BR-24
    )
