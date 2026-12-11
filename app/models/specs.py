"""Спецификации и нормы расхода (spec.md FR-03, FR-04, §9.2).

Версионность: изменение активной спецификации, использованной в проведенных
документах, создаёт новую версию; уникальность (продукт, версия).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from . import Base
from ..types import qty_type


class Specification(Base):
    __tablename__ = "specifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("product_id", "version", name="uq_spec_product_version"),
        CheckConstraint("status IN ('ACTIVE','ARCHIVED')", name="ck_spec_status"),
    )


class SpecificationItem(Base):
    __tablename__ = "specification_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    specification_id: Mapped[int] = mapped_column(
        ForeignKey("specifications.id"), nullable=False
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("nomenclature.id"), nullable=False)
    qty_per_unit: Mapped[object] = mapped_column(qty_type(), nullable=False)

    __table_args__ = (
        UniqueConstraint("specification_id", "material_id", name="uq_spec_item_pair"),
        CheckConstraint("qty_per_unit > 0", name="ck_spec_item_qty"),
    )
