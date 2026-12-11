"""Схемы справочников ядра (spec.md §10.2)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class NomenclatureCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    sku: str = Field(min_length=1, max_length=64)
    type: str = Field(pattern="^(MATERIAL|PRODUCT)$")
    unit: str = Field(default="шт", min_length=1, max_length=10)
    photo_url: str | None = Field(default=None, max_length=500)
    is_active: bool = True


class NomenclatureUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    sku: str | None = Field(default=None, min_length=1, max_length=64)
    type: str | None = Field(default=None, pattern="^(MATERIAL|PRODUCT)$")
    unit: str | None = Field(default=None, min_length=1, max_length=10)
    photo_url: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None


class NomenclatureOut(BaseModel):
    id: int
    name: str
    sku: str
    type: str
    unit: str
    photo_url: str | None
    is_active: bool


class NomenclatureOption(BaseModel):
    id: int
    name: str
    sku: str
    type: str
    unit: str


class CounterpartyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    inn: str | None = Field(default=None, max_length=12)
    contacts: str | None = Field(default=None, max_length=300)
    is_supplier: bool = False
    is_customer: bool = False
    is_active: bool = True


class CounterpartyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    inn: str | None = Field(default=None, max_length=12)
    contacts: str | None = Field(default=None, max_length=300)
    is_supplier: bool | None = None
    is_customer: bool | None = None
    is_active: bool | None = None


class CounterpartyOut(BaseModel):
    id: int
    name: str
    inn: str | None
    contacts: str | None
    is_supplier: bool
    is_customer: bool
    is_active: bool


class CounterpartyOption(BaseModel):
    id: int
    name: str
    inn: str | None


class WarehouseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    type: str = Field(pattern="^(MATERIALS|WORKSHOP|FINISHED)$")
    is_active: bool = True


class WarehouseOut(BaseModel):
    id: int
    name: str
    type: str
    is_active: bool


class UserCreate(BaseModel):
    login: str = Field(min_length=1, max_length=64)
    full_name: str = Field(min_length=1, max_length=200)
    role: str
    is_active: bool = True


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    role: str | None = None
    is_active: bool | None = None


class UserOut(BaseModel):
    id: int
    login: str
    full_name: str
    role: str
    is_active: bool


class StockRulePut(BaseModel):
    nomenclature_id: int
    warehouse_id: int
    min_qty: str = Field(pattern=r"^\d+(\.\d{1,3})?$", description="≥ 0, до 3 знаков")


class StockRuleOut(BaseModel):
    id: int
    nomenclature_id: int
    nomenclature_name: str
    sku: str
    unit: str
    warehouse_id: int
    warehouse_name: str
    min_qty: str


class CompanySettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    inn: str | None = Field(default=None, max_length=12)
    kpp: str | None = Field(default=None, max_length=12)
    address: str | None = Field(default=None, max_length=300)
    phone: str | None = Field(default=None, max_length=50)
    logo_url: str | None = Field(default=None, max_length=500)
    director_name: str | None = Field(default=None, max_length=200)
    chief_accountant_name: str | None = Field(default=None, max_length=200)


class CompanySettingsOut(BaseModel):
    id: int
    name: str
    inn: str | None
    kpp: str | None
    address: str | None
    phone: str | None
    logo_url: str | None
    director_name: str | None
    chief_accountant_name: str | None
