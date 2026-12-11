"""Схемы производства: спецификации, выпуск, канбан (spec.md §6.3, §6.7)."""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field

from ..procurement.schemas import MONEY_PATTERN, QTY_PATTERN


class SpecificationItemIn(BaseModel):
    material_id: int
    qty_per_unit: str = Field(pattern=QTY_PATTERN)  # > 0 проверяет сервис


class SpecificationCreate(BaseModel):
    product_id: int
    name: str | None = Field(default=None, max_length=200)
    items: list[SpecificationItemIn] = []


class SpecificationUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    items: list[SpecificationItemIn] | None = None  # изменение состава → новая версия (FR-04)
    status: str | None = Field(default=None, pattern="^(ACTIVE|ARCHIVED)$")


class SpecificationOut(BaseModel):
    id: int
    product_id: int
    product_name: str
    name: str
    version: int
    status: str
    items: list[dict] = []
    planned_unit_cost: str | None = None  # только роли с правом на деньги


class AvailabilityOut(BaseModel):
    specification_id: int
    warehouse_id: int
    max_producible: str
    qty: str | None = None
    can_produce: bool | None = None
    lines: list[dict] = []
    planned: dict | None = None  # только для ролей с правом на деньги


class ProductionCreate(BaseModel):
    doc_date: date | None = None
    specification_id: int
    qty: str = Field(pattern=QTY_PATTERN)
    source_warehouse_id: int
    target_warehouse_id: int
    comment: str | None = Field(default=None, max_length=500)


class ProductionUpdate(BaseModel):
    doc_date: date | None = None
    specification_id: int | None = None
    qty: str | None = Field(default=None, pattern=QTY_PATTERN)
    source_warehouse_id: int | None = None
    target_warehouse_id: int | None = None
    comment: str | None = Field(default=None, max_length=500)
    version: int | None = None


class ProductionLineOut(BaseModel):
    id: int
    material_id: int
    name: str
    sku: str
    unit: str
    norm_qty: str
    required_qty: str
    unit_cost: str | None = None  # деньги: по правам
    amount: str | None = None


class ProductionOut(BaseModel):
    id: int
    number: str
    doc_date: str
    specification_id: int
    specification_name: str
    product_id: int
    product_name: str
    qty: str
    source_warehouse_id: int
    source_warehouse_name: str
    target_warehouse_id: int
    target_warehouse_name: str
    status: str
    comment: str | None
    posted_at: str | None
    version: int
    lines: list[ProductionLineOut] = []
    material_cost: str | None = None
    unit_cost: str | None = None
    total_cost: str | None = None
    task_id: int | None = None


class TaskCreate(BaseModel):
    product_id: int
    specification_id: int
    qty: str = Field(pattern=QTY_PATTERN)
    due_date: date | None = None
    assignee_id: int | None = None


class TaskTransition(BaseModel):
    to: str = Field(pattern="^(READY|IN_WORK|RELEASED|SHIPPED|CANCELLED)$")


class TaskOut(BaseModel):
    id: int
    number: str
    product_id: int
    product_name: str
    specification_id: int
    qty: str
    unit: str
    due_date: str | None
    status: str
    assignee_id: int | None
    assignee_name: str | None
    production_id: int | None
    shipped_qty: str
    available: bool | None = None
    shortage_summary: str | None = None
