"""Схемы поступлений (spec.md FR-08..FR-12).

Количества и цены принимаются строками (Decimal без float).
Обязательные поля допускают None на входе, чтобы сервис вернул
REQUIRED_FIELD с русским текстом («Укажите поставщика.», AC-14).
"""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field

QTY_PATTERN = r"^\d+(\.\d{1,3})?$"  # > 0 проверяет сервис
MONEY_PATTERN = r"^\d+(\.\d{1,2})?$"  # >= 0


class ReceiptLineIn(BaseModel):
    material_id: int
    qty: str = Field(pattern=QTY_PATTERN)
    price: str = Field(default="0", pattern=MONEY_PATTERN)


class ReceiptCreate(BaseModel):
    doc_date: date | None = None
    supplier_id: int | None = None
    warehouse_id: int | None = None
    comment: str | None = Field(default=None, max_length=500)
    lines: list[ReceiptLineIn] = []


class ReceiptUpdate(BaseModel):
    doc_date: date | None = None
    supplier_id: int | None = None
    warehouse_id: int | None = None
    comment: str | None = Field(default=None, max_length=500)
    lines: list[ReceiptLineIn] | None = None
    version: int | None = None  # оптимистичная блокировка (CONCURRENT_UPDATE)


class ReceiptLineOut(BaseModel):
    id: int
    material_id: int
    name: str
    sku: str
    unit: str
    qty: str
    price: str
    amount: str


class ReceiptOut(BaseModel):
    id: int
    number: str
    doc_date: str
    supplier_id: int
    supplier_name: str
    warehouse_id: int
    warehouse_name: str
    status: str
    total_amount: str
    comment: str | None
    posted_at: str | None
    version: int
    lines: list[ReceiptLineOut] = []
