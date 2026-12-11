"""Справочники ядра: пользователи, склады, номенклатура, контрагенты,
минимальные остатки, настройки организации (spec.md §9.2)."""
from __future__ import annotations

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from . import Base
from ..types import avg_cost_type, qty_type


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    login: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)  # вне демо (FR-07)

    __table_args__ = (
        CheckConstraint(
            "role IN ('ADMIN','PURCHASER','STOREKEEPER','PRODUCTION','SALES','DIRECTOR')",
            name="ck_users_role",
        ),
    )


class Warehouse(Base):
    __tablename__ = "warehouses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(150), unique=True, nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (
        CheckConstraint("type IN ('MATERIALS','WORKSHOP','FINISHED')", name="ck_warehouses_type"),
    )


class Nomenclature(Base):
    __tablename__ = "nomenclature"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    sku: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    unit: Mapped[str] = mapped_column(String(10), nullable=False, default="шт")
    photo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (CheckConstraint("type IN ('MATERIAL','PRODUCT')", name="ck_nomenclature_type"),)


class Counterparty(Base):
    """FR-02: один контрагент может быть и поставщиком, и покупателем."""

    __tablename__ = "counterparties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    inn: Mapped[str | None] = mapped_column(String(12), nullable=True)
    contacts: Mapped[str | None] = mapped_column(String(300), nullable=True)
    is_supplier: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_customer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    __table_args__ = (
        CheckConstraint("(is_supplier = 1 OR is_customer = 1)", name="ck_counterparties_role"),
    )


class StockRule(Base):
    """FR-06/D-08: минимальный остаток по паре «номенклатура + склад»."""

    __tablename__ = "stock_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nomenclature_id: Mapped[int] = mapped_column(
        ForeignKey("nomenclature.id"), nullable=False
    )
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), nullable=False)
    min_qty: Mapped[object] = mapped_column(qty_type(), nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("nomenclature_id", "warehouse_id", name="uq_stock_rules_pair"),
        CheckConstraint("min_qty >= 0", name="ck_stock_rules_min"),
    )


class CompanySettings(Base):
    """Одна запись (id=1). FR-39: реквизиты для печатных форм."""

    __tablename__ = "company_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    inn: Mapped[str | None] = mapped_column(String(12), nullable=True)
    kpp: Mapped[str | None] = mapped_column(String(12), nullable=True)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    director_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    chief_accountant_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
