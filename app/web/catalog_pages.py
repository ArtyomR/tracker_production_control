"""Страницы справочников: номенклатура, контрагенты, минимальные остатки
(spec.md FR-01..FR-03, FR-06, §11.3). Списки + простые формы создания;
права жестко проверяются зависимостями, сервисы дополнительно режут scope
по роли (закупщику тип номенклатуры и флаги контрагента задаёт сервер).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from types import SimpleNamespace

from ..auth.deps import csrf_check, require, require_any
from ..auth.permissions import caps_of
from ..core import service as core_service
from ..db import get_db
from ..models import User
from ..templating import templates
from ..types import NomenclatureType, Role
from .forms import form_of, parse_decimal_str, parse_int
from .pages import set_flash
from .stock_pages import allowed_warehouses

router = APIRouter()


# --- Номенклатура -------------------------------------------------------------

@router.get("/nomenclature")
def nomenclature_page(
    request: Request,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("nomenclature.view.materials", "nomenclature.view.products")
    ),
):
    rows = core_service.list_nomenclature(
        db, user=user, type_=None, q=q, active=None, context=None
    )
    caps = caps_of(user.role)
    return templates.TemplateResponse(
        request,
        "nomenclature/list.html",
        {
            "rows": rows,
            "q": q or "",
            "can_manage_materials": "nomenclature.manage.materials" in caps,
            "can_manage_products": "nomenclature.manage.products" in caps,
        },
    )


@router.post("/nomenclature/create")
async def nomenclature_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("nomenclature.manage.materials", "nomenclature.manage.products")
    ),
):
    await csrf_check(request)
    form = await form_of(request)
    # Тип ограничен правами роли: закупщику сервер жестко ставит MATERIAL (FR-01).
    manage: set[str] = set()
    if "nomenclature.manage.materials" in caps_of(user.role):
        manage.add(NomenclatureType.MATERIAL.value)
    if "nomenclature.manage.products" in caps_of(user.role):
        manage.add(NomenclatureType.PRODUCT.value)
    type_ = str(form.get("type") or "").strip()
    if type_ not in manage:
        if len(manage) == 1:
            type_ = next(iter(manage))
        else:
            type_ = None
    data = SimpleNamespace(
        name=str(form.get("name") or ""),
        sku=str(form.get("sku") or ""),
        type=type_,
        unit=str(form.get("unit") or "").strip() or "шт",
        photo_url=None,
        is_active=True,
    )
    nom = core_service.create_nomenclature(db, data, user=user)
    set_flash(request, "success", f"Номенклатура «{nom.name}» добавлена.")
    return RedirectResponse("/nomenclature", status_code=303)


# --- Контрагенты ---------------------------------------------------------------

@router.get("/counterparties")
def counterparties_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("counterparties.view.suppliers", "counterparties.view.customers")
    ),
):
    rows = core_service.list_counterparties(db, user=user, type_=None)
    caps = caps_of(user.role)
    return templates.TemplateResponse(
        request,
        "counterparties/list.html",
        {
            "rows": rows,
            "can_manage_suppliers": "counterparties.manage.suppliers" in caps,
            "can_manage_customers": "counterparties.manage.customers" in caps,
        },
    )


@router.post("/counterparties/create")
async def counterparties_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("counterparties.manage.suppliers", "counterparties.manage.customers")
    ),
):
    await csrf_check(request)
    form = await form_of(request)

    def flag(name: str) -> bool:
        return str(form.get(name) or "").strip().lower() in {"1", "on", "true", "yes"}

    is_supplier, is_customer = flag("is_supplier"), flag("is_customer")
    # Закупщику is_supplier=true принудительно, продажнику is_customer=true (FR-02).
    if user.role == Role.PURCHASER.value:
        is_supplier, is_customer = True, False
    elif user.role == Role.SALES.value:
        is_supplier, is_customer = False, True
    data = SimpleNamespace(
        name=str(form.get("name") or ""),
        inn=str(form.get("inn") or "").strip() or None,
        contacts=str(form.get("contacts") or "").strip() or None,
        is_supplier=is_supplier,
        is_customer=is_customer,
        is_active=True,
    )
    cp = core_service.create_counterparty(db, data, user=user)
    set_flash(request, "success", f"Контрагент «{cp.name}» добавлен.")
    return RedirectResponse("/counterparties", status_code=303)


# --- Минимальные остатки (FR-06) ------------------------------------------------

@router.get("/stock-rules")
def stock_rules_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("stock_rules.manage")),
):
    rows = core_service.list_stock_rules(db)
    options = core_service.list_nomenclature(
        db, user=user, type_=None, q=None, active=True, context="options"
    )
    return templates.TemplateResponse(
        request,
        "stockrules/list.html",
        {
            "rows": rows,
            "options": options,
            "warehouses": allowed_warehouses(db, user),
        },
    )


@router.post("/stock-rules/update")
async def stock_rules_update_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("stock_rules.manage")),
):
    await csrf_check(request)
    form = await form_of(request)
    data = SimpleNamespace(
        nomenclature_id=parse_int(form.get("nomenclature_id")),
        warehouse_id=parse_int(form.get("warehouse_id")),
        min_qty=parse_decimal_str(form.get("min_qty"), "минимальный остаток"),
    )
    rule = core_service.put_stock_rule(db, data, user=user)
    set_flash(request, "success", "Минимальный остаток сохранён.")
    return RedirectResponse(
        f"/stock-rules#rule-{rule.id}", status_code=303
    )
