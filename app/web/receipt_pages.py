"""Страницы поступлений (spec.md §5.1, §11.2, FR-08..FR-12).

Server-rendered формы: POST на страницы-роуты (CSRF), вызов сервисов
procurement.service напрямую; ошибки AppError обрабатывает глобальный
обработчик main.py (flash + возврат назад). Проведённый документ —
read-only (BR-05, §11.3).
"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from types import SimpleNamespace

from ..auth.deps import csrf_check, require
from ..auth.permissions import can_see_field, caps_of
from ..core import service as core_service
from ..db import get_db
from ..models import Nomenclature, ReceiptLine, User
from ..procurement import service as procurement_service
from ..templating import templates
from ..types import DocStatus, NomenclatureType, WarehouseType
from ..serialize import dec_money, dec_qty
from .forms import form_lines, parse_date, parse_int
from .pages import set_flash

router = APIRouter()


def _form_options(db: Session, user: User) -> tuple[list, list, list]:
    """Поставщики, MATERIAL-склады, материалы — для селектов карточки."""
    suppliers = core_service.list_counterparties(db, user=user, type_="SUPPLIER")
    warehouses = [
        w
        for w in core_service.list_warehouses(db)
        if w.type == WarehouseType.MATERIALS.value and w.is_active
    ]
    materials = core_service.list_nomenclature(
        db, user=user, type_=NomenclatureType.MATERIAL.value, q=None, active=True,
        context="options",
    )
    return suppliers, warehouses, materials


def _doc_lines(db: Session, doc) -> list[dict]:
    """Строки документа для карточки (значения для input/display)."""
    lines = []
    for line in db.scalars(
        select(ReceiptLine).where(ReceiptLine.receipt_id == doc.id).order_by(ReceiptLine.id)
    ):
        nom = db.get(Nomenclature, line.material_id)
        lines.append(
            {
                "material_id": line.material_id,
                "name": nom.name if nom else f"#{line.material_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "qty": dec_qty(line.qty),
                "price": dec_money(line.price),
                "amount": dec_money(line.amount),
            }
        )
    return lines


async def _receipt_data_from_form(request: Request) -> SimpleNamespace:
    """Данные шапки и строк из HTML-формы → объект для сервисов."""
    form = await request.form()
    return SimpleNamespace(
        doc_date=parse_date(form.get("doc_date"), "дата документа"),
        supplier_id=parse_int(form.get("supplier_id")),
        warehouse_id=parse_int(form.get("warehouse_id")),
        comment=str(form.get("comment") or "").strip(),
        lines=form_lines(form),
        version=parse_int(form.get("version")),
    )


# --- Список -------------------------------------------------------------------

@router.get("/receipts")
def receipts_list(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.view")),
):
    items = procurement_service.list_receipts(db, user=user, status=status, q=None)
    return templates.TemplateResponse(
        request,
        "receipts/list.html",
        {
            "items": items,
            "status": status or "",
            "can_manage": "receipts.manage" in caps_of(user.role),
            "see_total": can_see_field(user.role, "receipt", "total_amount"),
        },
    )


# --- Создание (литеральные маршруты раньше /{receipt_id}) ----------------------

@router.get("/receipts/new")
def receipt_new_page(
    request: Request,
    material_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    suppliers, warehouses, materials = _form_options(db, user)
    lines = [
        {"material_id": material_id, "name": "", "sku": "", "unit": "", "qty": "", "price": ""}
    ]
    return templates.TemplateResponse(
        request,
        "receipts/card.html",
        {
            "doc": None,
            "lines": lines,
            "suppliers": suppliers,
            "warehouses": warehouses,
            "materials": materials,
            "editable": True,
            "today": date.today().isoformat(),
            "version": None,
            "see_price": True,
            "see_amount": True,
            "see_total": True,
        },
    )


@router.post("/receipts/new/save")
async def receipt_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    await csrf_check(request)
    data = await _receipt_data_from_form(request)
    doc = procurement_service.create_receipt(db, data, user=user)
    set_flash(request, "success", f"Черновик поступления {doc.number} сохранён.")
    return RedirectResponse(f"/receipts/{doc.id}", status_code=303)


# --- Карточка и операции над существующим документом ---------------------------

@router.get("/receipts/{receipt_id}")
def receipt_card_page(
    receipt_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.view")),
):
    doc = procurement_service.get_receipt(db, receipt_id)
    caps = caps_of(user.role)
    is_draft = doc.status == DocStatus.DRAFT.value
    editable = is_draft and "receipts.manage" in caps
    suppliers, warehouses, materials = _form_options(db, user)
    return templates.TemplateResponse(
        request,
        "receipts/card.html",
        {
            "doc": doc,
            "lines": _doc_lines(db, doc),
            "suppliers": suppliers,
            "warehouses": warehouses,
            "materials": materials,
            "editable": editable,
            "today": date.today().isoformat(),
            "version": doc.version,
            "can_post": is_draft and "receipts.post" in caps,
            "can_unpost": doc.status == DocStatus.POSTED.value and "doc.unpost" in caps,
            "can_cancel": is_draft and "receipts.manage" in caps,
            "can_print": "print.receipt" in caps,
            "see_price": can_see_field(user.role, "receipt", "price"),
            "see_amount": can_see_field(user.role, "receipt", "amount"),
            "see_total": can_see_field(user.role, "receipt", "total_amount"),
        },
    )


@router.post("/receipts/{receipt_id}/save")
async def receipt_save_page(
    receipt_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    await csrf_check(request)
    data = await _receipt_data_from_form(request)
    doc = procurement_service.update_receipt(db, receipt_id, data, user=user)
    set_flash(request, "success", f"Черновик поступления {doc.number} сохранён.")
    return RedirectResponse(f"/receipts/{doc.id}", status_code=303)


@router.post("/receipts/{receipt_id}/post-page")
async def receipt_post_page(
    receipt_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.post")),
):
    await csrf_check(request)
    doc = procurement_service.post_receipt(db, receipt_id, user=user)
    set_flash(request, "success", f"Документ {doc.number} проведён.")
    return RedirectResponse(f"/receipts/{doc.id}", status_code=303)


@router.post("/receipts/{receipt_id}/unpost-page")
async def receipt_unpost_page(
    receipt_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    await csrf_check(request)
    doc = procurement_service.unpost_receipt(db, receipt_id, user=user)
    set_flash(request, "success", f"Проведение документа {doc.number} отменено.")
    return RedirectResponse(f"/receipts/{doc.id}", status_code=303)


@router.post("/receipts/{receipt_id}/cancel-page")
async def receipt_cancel_page(
    receipt_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    await csrf_check(request)
    doc = procurement_service.cancel_receipt(db, receipt_id, user=user)
    set_flash(request, "warning", f"Документ {doc.number} отменён.")
    return RedirectResponse("/receipts", status_code=303)
