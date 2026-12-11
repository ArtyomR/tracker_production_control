"""/api/v1: справочники ядра (spec.md §10.2)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..auth.deps import get_current_user, require, require_any
from ..db import get_db
from ..models import User
from ..serialize import dec_qty
from . import service
from .schemas import (
    CompanySettingsOut,
    CompanySettingsUpdate,
    CounterpartyCreate,
    CounterpartyOut,
    CounterpartyUpdate,
    NomenclatureCreate,
    NomenclatureOption,
    NomenclatureOut,
    NomenclatureUpdate,
    StockRuleOut,
    StockRulePut,
    UserCreate,
    UserOut,
    UserUpdate,
    WarehouseCreate,
    WarehouseOut,
)

router = APIRouter(tags=["core"])


def _nom_out(row) -> dict:
    return NomenclatureOut(
        id=row.id, name=row.name, sku=row.sku, type=row.type, unit=row.unit,
        photo_url=row.photo_url, is_active=row.is_active,
    ).model_dump()


# --- Номенклатура ------------------------------------------------------------

@router.get("/nomenclature")
def get_nomenclature(
    type_: str | None = Query(default=None, alias="type"),
    q: str | None = None,
    active: bool | None = None,
    context: str | None = Query(default=None, pattern="^(list|options)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("nomenclature.view.materials", "nomenclature.view.products")),
):
    rows = service.list_nomenclature(db, user=user, type_=type_, q=q, active=active, context=context)
    if context == "options":
        return {
            "items": [
                NomenclatureOption(id=r.id, name=r.name, sku=r.sku, type=r.type, unit=r.unit).model_dump()
                for r in rows
            ]
        }
    return {"items": [_nom_out(r) for r in rows]}


@router.post("/nomenclature", status_code=201)
def post_nomenclature(
    data: NomenclatureCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("nomenclature.manage.materials", "nomenclature.manage.products")),
):
    row = service.create_nomenclature(db, data, user=user)
    return _nom_out(row)


@router.patch("/nomenclature/{nomenclature_id}")
def patch_nomenclature(
    nomenclature_id: int,
    data: NomenclatureUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("nomenclature.manage.materials", "nomenclature.manage.products")),
):
    row = service.update_nomenclature(db, nomenclature_id, data, user=user)
    return _nom_out(row)


# --- Контрагенты -------------------------------------------------------------

def _cp_out(row) -> dict:
    return CounterpartyOut(
        id=row.id, name=row.name, inn=row.inn, contacts=row.contacts,
        is_supplier=row.is_supplier, is_customer=row.is_customer, is_active=row.is_active,
    ).model_dump()


@router.get("/counterparties")
def get_counterparties(
    type_: str | None = Query(default=None, alias="type"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("counterparties.view.suppliers", "counterparties.view.customers")),
):
    rows = service.list_counterparties(db, user=user, type_=type_)
    return {"items": [_cp_out(r) for r in rows]}


@router.get("/counterparties/options")
def get_counterparties_options(
    type_: str = Query(pattern="^(SUPPLIER|CUSTOMER)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("counterparties.view.suppliers", "counterparties.view.customers")),
):
    rows = service.list_counterparties(db, user=user, type_=type_)
    return {"items": [{"id": r.id, "name": r.name, "inn": r.inn} for r in rows]}


@router.post("/counterparties", status_code=201)
def post_counterparties(
    data: CounterpartyCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("counterparties.manage.suppliers", "counterparties.manage.customers")),
):
    row = service.create_counterparty(db, data, user=user)
    return _cp_out(row)


@router.patch("/counterparties/{counterparty_id}")
def patch_counterparties(
    counterparty_id: int,
    data: CounterpartyUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("counterparties.manage.suppliers", "counterparties.manage.customers")),
):
    row = service.update_counterparty(db, counterparty_id, data, user=user)
    return _cp_out(row)


# --- Склады ------------------------------------------------------------------

@router.get("/warehouses")
def get_warehouses(
    db: Session = Depends(get_db),
    user: User = Depends(require("warehouses.view")),
):
    rows = service.list_warehouses(db)
    return {
        "items": [
            WarehouseOut(id=w.id, name=w.name, type=w.type, is_active=w.is_active).model_dump()
            for w in rows
        ]
    }


@router.post("/warehouses", status_code=201)
def post_warehouses(
    data: WarehouseCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("warehouses.manage")),
):
    w = service.create_warehouse(db, data, user=user)
    return WarehouseOut(id=w.id, name=w.name, type=w.type, is_active=w.is_active).model_dump()


# --- Пользователи ------------------------------------------------------------

@router.get("/users")
def get_users(
    db: Session = Depends(get_db),
    user: User = Depends(require("users.manage")),
):
    return {
        "items": [
            UserOut(id=u.id, login=u.login, full_name=u.full_name, role=u.role,
                    is_active=u.is_active).model_dump()
            for u in service.list_users(db)
        ]
    }


@router.post("/users", status_code=201)
def post_users(
    data: UserCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("users.manage")),
):
    u = service.create_user(db, data, user=user)
    return UserOut(id=u.id, login=u.login, full_name=u.full_name, role=u.role,
                   is_active=u.is_active).model_dump()


@router.patch("/users/{user_id}")
def patch_user(
    user_id: int,
    data: UserUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("users.manage")),
):
    u = service.update_user(db, user_id, data, user=user)
    return UserOut(id=u.id, login=u.login, full_name=u.full_name, role=u.role,
                   is_active=u.is_active).model_dump()


# --- Минимальные остатки (FR-06) ----------------------------------------------

@router.get("/stock-rules")
def get_stock_rules(
    db: Session = Depends(get_db),
    user: User = Depends(require("stock_rules.manage")),
):
    rows = service.list_stock_rules(db)
    return {
        "items": [
            StockRuleOut(
                id=r["id"], nomenclature_id=r["nomenclature_id"],
                nomenclature_name=r["nomenclature_name"], sku=r["sku"], unit=r["unit"],
                warehouse_id=r["warehouse_id"], warehouse_name=r["warehouse_name"],
                min_qty=dec_qty(r["min_qty"]),
            ).model_dump()
            for r in rows
        ]
    }


@router.put("/stock-rules")
def put_stock_rule(
    data: StockRulePut,
    db: Session = Depends(get_db),
    user: User = Depends(require("stock_rules.manage")),
):
    rule = service.put_stock_rule(db, data, user=user)
    return {"id": rule.id, "nomenclature_id": rule.nomenclature_id,
            "warehouse_id": rule.warehouse_id, "min_qty": dec_qty(rule.min_qty)}


# --- Настройки организации (FR-39) ---------------------------------------------

@router.get("/settings")
def get_settings(
    db: Session = Depends(get_db),
    user: User = Depends(require("settings.manage")),
):
    row = service.get_settings(db)
    return CompanySettingsOut(
        id=row.id, name=row.name, inn=row.inn, kpp=row.kpp, address=row.address,
        phone=row.phone, logo_url=row.logo_url, director_name=row.director_name,
        chief_accountant_name=row.chief_accountant_name,
    ).model_dump()


@router.put("/settings")
def put_settings(
    data: CompanySettingsUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("settings.manage")),
):
    row = service.update_settings(db, data, user=user)
    return CompanySettingsOut(
        id=row.id, name=row.name, inn=row.inn, kpp=row.kpp, address=row.address,
        phone=row.phone, logo_url=row.logo_url, director_name=row.director_name,
        chief_accountant_name=row.chief_accountant_name,
    ).model_dump()
