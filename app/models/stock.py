"""Остатки и движения склада (spec.md §9.2, §9.3).

stock_balances — быстрый срез; stock_movements — источник истины (append-only).
Остаток всегда можно пересчитать как сумму движений.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from . import Base
from ..types import avg_cost_type, money_type, qty_type


class StockBalance(Base):
    __tablename__ = "stock_balances"

    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id"), primary_key=True
    )
    nomenclature_id: Mapped[int] = mapped_column(
        ForeignKey("nomenclature.id"), primary_key=True
    )
    # Хранится масштабированный INTEGER (×10³): CHECK эквивалентен qty >= 0 (§9.1).
    qty: Mapped[object] = mapped_column(qty_type(), nullable=False, default=0)
    avg_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __table_args__ = (CheckConstraint("qty >= 0", name="ck_balances_qty"),)


class StockMovement(Base):
    __tablename__ = "stock_movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    movement_type: Mapped[str] = mapped_column(String(32), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(20), nullable=False)
    doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    doc_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    nomenclature_id: Mapped[int] = mapped_column(
        ForeignKey("nomenclature.id"), nullable=False
    )
    qty_delta: Mapped[object] = mapped_column(qty_type(), nullable=False)
    unit_cost: Mapped[object] = mapped_column(avg_cost_type(), nullable=False, default=0)
    total_cost: Mapped[object] = mapped_column(money_type(), nullable=False, default=0)
    reversal_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_movements.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "movement_type IN ('OPENING','RECEIPT','PRODUCTION_CONSUMPTION','PRODUCTION_OUTPUT',"
            "'SHIPMENT','TRANSFER_OUT','TRANSFER_IN','ADJUSTMENT','REVERSAL')",
            name="ck_movements_type",
        ),
        Index("ix_movements_wh_nom", "warehouse_id", "nomenclature_id", "created_at"),
        Index("ix_movements_doc", "doc_type", "doc_id"),
    )
