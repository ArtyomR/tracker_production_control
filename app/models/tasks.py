"""Производственные задания канбана (spec.md FR-34..FR-38, §12.7).

production_id/shipment_id — ссылки на последний созданный из карточки документ;
отгруженное количество считается по проведенным отгрузкам: с task_id (1:N) и без
привязки к заданию (распределяются по выпущенным заданиям того же продукта).
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from . import Base
from ..types import qty_type


class ProductionTask(Base):
    __tablename__ = "production_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, nullable=False)  # T-0001
    product_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    specification_id: Mapped[int] = mapped_column(ForeignKey("specifications.id"), nullable=False)
    qty: Mapped[object] = mapped_column(qty_type(), nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="NEW")
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    production_id: Mapped[int | None] = mapped_column(
        ForeignKey("productions.id"), nullable=True
    )
    shipment_id: Mapped[int | None] = mapped_column(ForeignKey("shipments.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "status IN ('NEW','READY','IN_WORK','RELEASED','SHIPPED','CANCELLED')",
            name="ck_tasks_status",
        ),
        CheckConstraint("qty > 0", name="ck_tasks_qty"),
    )
