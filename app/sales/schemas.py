"""Схемы отгрузок (spec.md FR-19..FR-22).

Финансовые поля выдаются по ролям: продажник видит цену продажи и выручку,
но не себестоимость и маржу (BR-09); кладовщик — только количества (§4.3).
"""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field

from ..procurement.schemas import MONEY_PATTERN, QTY_PATTERN


class ShipmentLineIn(BaseModel):
    product_id: int
    qty: str = Field(pattern=QTY_PATTERN)
    price: str = Field(pattern=r"^\d+(\.\d{1,2})?$")  # > 0 проверяет сервис


class ShipmentCreate(BaseModel):
    doc_date: date | None = None
    customer_id: int | None = None
    warehouse_id: int | None = None
    comment: str | None = Field(default=None, max_length=500)
    lines: list[ShipmentLineIn] = []
    task_id: int | None = None  # отгрузка из карточки канбана


class ShipmentUpdate(BaseModel):
    doc_date: date | None = None
    customer_id: int | None = None
    warehouse_id: int | None = None
    comment: str | None = Field(default=None, max_length=500)
    lines: list[ShipmentLineIn] | None = None
    version: int | None = None


class ShipmentLineOut(BaseModel):
    id: int
    product_id: int
    name: str
    sku: str
    unit: str
    qty: str
    price: str | None = None
    amount: str | None = None
    unit_cost: str | None = None
    cost_amount: str | None = None


class ShipmentOut(BaseModel):
    id: int
    number: str
    doc_date: str
    customer_id: int
    customer_name: str
    warehouse_id: int
    warehouse_name: str
    status: str
    comment: str | None
    posted_at: str | None
    version: int
    task_id: int | None
    lines: list[ShipmentLineOut] = []
    total_revenue: str | None = None
    total_cost: str | None = None
    margin: str | None = None
    margin_pct: str | None = None
