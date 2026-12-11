"""Страницы Этапов 4–5: отгрузки, перемещения, инвентаризация, админка
(spec.md §5.2, §5.4, §5.5, §11.2, FR-19..FR-22, FR-25, FR-26, FR-42..FR-45).

Паттерны как в receipt_pages: POST на страницные роуты (CSRF), вызов готовых
сервисов напрямую; ошибки AppError обрабатывает глобальный обработчик main.py
(flash-плашка + возврат назад). Проведённый документ — read-only (BR-05, §11.3).
Денежные колонки — по can_see_field (BR-09/BR-11): поле вне allow-list роли
не рендерится вообще; кладовщику в отгрузке — только количества.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.deps import csrf_check, require, require_any
from ..auth.permissions import can_see_field, caps_of, has_cap
from ..core import service as core_service
from ..db import get_db
from ..models import AdjustmentLine, AuditLog, Nomenclature, ShipmentLine, TransferLine, User
from ..sales import service as sales_service
from ..seed import reset_demo
from ..serialize import dec_cost, dec_money, dec_qty
from ..templating import templates
from ..types import DOC_STATUS_RU, DocStatus, NomenclatureType, Role, WarehouseType
from ..warehouse import transfers_adjustments as wa_service
from .forms import parse_date, parse_decimal_str, parse_int
from .pages import set_flash
from .stock_pages import allowed_warehouses

router = APIRouter()

# Русские подписи типов сущностей аудита (колонка «Документ»).
ENTITY_TYPE_RU = {
    "receipt": "Поступление",
    "production": "Выпуск",
    "shipment": "Отгрузка",
    "transfer": "Перемещение",
    "adjustment": "Инвентаризация",
    "nomenclature": "Номенклатура",
    "counterparty": "Контрагент",
    "warehouse": "Склад",
    "user": "Пользователь",
    "company_settings": "Настройки",
    "stock_rule": "Мин. остатки",
    "task": "Задание",
    "system": "Система",
}

STATUS_BADGE = {
    "DRAFT": "text-bg-secondary",
    "POSTED": "text-bg-success",
    "CANCELLED": "text-bg-danger",
}

MONEY_QUANT = Decimal("0.01")
ZERO = Decimal(0)


def _flags(user: User) -> SimpleNamespace:
    """Денежная видимость карточки отгрузки (§4.3): sales — цена/выручка,
    director/admin — плюс себестоимость/маржа, storekeeper — только количества."""
    return SimpleNamespace(
        see_price=can_see_field(user.role, "shipment", "price"),
        see_revenue=can_see_field(user.role, "shipment", "total_revenue"),
        # «margin» storefront'у и кладовщику запрещен → остаётся admin/director
        see_cost=can_see_field(user.role, "shipment", "margin"),
        can_manage="shipments.manage" in caps_of(user.role),
        can_print="print.shipment" in caps_of(user.role),
    )


def _shipment_options(db: Session, user: User) -> tuple[list, list, list]:
    """Покупатели, FINISHED-склады, готовая продукция — селекты карточки."""
    customers = core_service.list_counterparties(db, user=user, type_="CUSTOMER")
    warehouses = [
        w
        for w in core_service.list_warehouses(db)
        if w.type == WarehouseType.FINISHED.value and w.is_active
    ]
    products = core_service.list_nomenclature(
        db, user=user, type_=NomenclatureType.PRODUCT.value, q=None, active=True,
        context="options",
    )
    return customers, warehouses, products


def _shipment_lines(db: Session, doc_id: int, flags: SimpleNamespace) -> list[dict]:
    """Строки отгрузки под флаги роли (запрещенных ключей нет вовсе)."""
    lines = []
    for line in db.scalars(
        select(ShipmentLine).where(ShipmentLine.shipment_id == doc_id).order_by(ShipmentLine.id)
    ):
        nom = db.get(Nomenclature, line.product_id)
        item = {
            "product_id": line.product_id,
            "name": nom.name if nom else f"#{line.product_id}",
            "sku": nom.sku if nom else "",
            "unit": nom.unit if nom else "шт",
            "qty": dec_qty(line.qty),
        }
        if flags.see_price:
            item["price"] = dec_money(line.price)
            item["amount"] = dec_money(line.amount)
        if flags.see_cost:
            item["unit_cost"] = dec_cost(line.unit_cost)
            item["cost_amount"] = dec_money(line.cost_amount)
        lines.append(item)
    return lines


async def _shipment_data(request: Request, *, with_version: bool) -> SimpleNamespace:
    form = await request.form()
    return SimpleNamespace(
        doc_date=parse_date(form.get("doc_date"), "дата документа"),
        customer_id=parse_int(form.get("customer_id")),
        warehouse_id=parse_int(form.get("warehouse_id")),
        comment=str(form.get("comment") or "").strip(),
        lines=_shipment_lines_from_form(form),
        version=parse_int(form.get("version")) if with_version else None,
        task_id=parse_int(form.get("task_id")),
    )


def _shipment_lines_from_form(form) -> list[SimpleNamespace]:
    """Строки отгрузки из формы: product_id / qty / price."""
    lines = []
    for pid, qty_, price_ in zip(
        form.getlist("product_id"), form.getlist("qty"), form.getlist("price")
    ):
        product_id = parse_int(pid)
        if product_id is None:
            continue
        lines.append(
            SimpleNamespace(
                product_id=product_id,
                qty=parse_decimal_str(qty_, "количество"),
                price=parse_decimal_str(price_, "цена продажи"),
            )
        )
    return lines


def _empty_line(**extra) -> dict:
    line = {"product_id": None, "name": "", "sku": "", "unit": "", "qty": "", "price": ""}
    line.update(extra)
    return line


# --- Отгрузки: список ----------------------------------------------------------

@router.get("/shipments")
def shipments_list(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.view")),
):
    items = sales_service.list_shipments(db, user=user, status=status, q=None)
    flags = _flags(user)
    return templates.TemplateResponse(
        request,
        "shipments/list.html",
        {
            "items": items,
            "status": status or "",
            "badge": STATUS_BADGE,
            "can_manage": flags.can_manage,
            "see_revenue": flags.see_revenue,
        },
    )


# --- Отгрузки: создание (литеральные маршруты раньше /{shipment_id}) ------------

@router.get("/shipments/new")
def shipment_new_page(
    request: Request,
    task_id: int | None = None,
    product_id: int | None = None,
    qty: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    """Создание отгрузки; из карточки канбана приходит ?task_id=N (FR-36)."""
    customers, warehouses, products = _shipment_options(db, user)
    flags = _flags(user)
    first_line = _empty_line()
    if product_id is not None:
        nom = db.get(Nomenclature, product_id)
        first_line.update(
            {
                "product_id": product_id,
                "name": nom.name if nom else "",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "",
                "qty": qty or "",
            }
        )
    return templates.TemplateResponse(
        request,
        "shipments/card.html",
        {
            "doc": None,
            "lines": [first_line],
            "customers": customers,
            "warehouses": warehouses,
            "products": products,
            "editable": True,
            "today": date.today().isoformat(),
            "version": None,
            "task_id": task_id,
            "badge": STATUS_BADGE,
            "see_price": flags.see_price,
            "see_revenue": flags.see_revenue,
            "see_cost": flags.see_cost,
            "can_post": False,
            "can_unpost": False,
            "can_cancel": False,
            "can_print": False,
            "show_torg12": False,
        },
    )


@router.post("/shipments/new/save")
async def shipment_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    await csrf_check(request)
    data = await _shipment_data(request, with_version=False)
    doc = sales_service.create_shipment(db, data, user=user)
    set_flash(request, "success", f"Черновик отгрузки {doc.number} сохранён.")
    return RedirectResponse(f"/shipments/{doc.id}", status_code=303)


# --- Отгрузки: карточка и операции ----------------------------------------------

@router.get("/shipments/{shipment_id}")
def shipment_card_page(
    shipment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.view")),
):
    doc = sales_service.get_shipment(db, shipment_id)
    flags = _flags(user)
    caps = caps_of(user.role)
    is_draft = doc.status == DocStatus.DRAFT.value
    editable = is_draft and flags.can_manage
    customers, warehouses, products = _shipment_options(db, user)
    out: dict = {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date,
        "customer_id": doc.customer_id,
        "warehouse_id": doc.warehouse_id,
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment or "",
        "posted_at": doc.posted_at,
    }
    if flags.see_revenue:
        out["total_revenue"] = dec_money(doc.total_revenue)
    if flags.see_cost:
        out["total_cost"] = dec_money(doc.total_cost)
        out["margin"] = dec_money(doc.margin)
        margin_pct = (doc.margin / doc.total_revenue * 100) if doc.total_revenue > 0 else ZERO
        out["margin_pct"] = format(margin_pct.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), "f")
    return templates.TemplateResponse(
        request,
        "shipments/card.html",
        {
            "doc": out,
            "lines": _shipment_lines(db, doc.id, flags),
            "customers": customers,
            "warehouses": warehouses,
            "products": products,
            "editable": editable,
            "today": date.today().isoformat(),
            "version": doc.version,
            "badge": STATUS_BADGE,
            "see_price": flags.see_price,
            "see_revenue": flags.see_revenue,
            "see_cost": flags.see_cost,
            "can_post": is_draft and "shipments.post" in caps,
            "can_unpost": doc.status == DocStatus.POSTED.value and "doc.unpost" in caps,
            "can_cancel": is_draft and flags.can_manage,
            "can_print": flags.can_print,
            "show_torg12": flags.can_print and flags.see_price,
        },
    )


@router.post("/shipments/{shipment_id}/save")
async def shipment_save_page(
    shipment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    await csrf_check(request)
    data = await _shipment_data(request, with_version=True)
    doc = sales_service.update_shipment(db, shipment_id, data, user=user)
    set_flash(request, "success", f"Черновик отгрузки {doc.number} сохранён.")
    return RedirectResponse(f"/shipments/{doc.id}", status_code=303)


@router.post("/shipments/{shipment_id}/post-page")
async def shipment_post_page(
    shipment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.post")),
):
    await csrf_check(request)
    doc = sales_service.post_shipment(db, shipment_id, user=user)
    set_flash(request, "success", f"Документ {doc.number} проведён.")
    return RedirectResponse(f"/shipments/{doc.id}", status_code=303)


@router.post("/shipments/{shipment_id}/unpost-page")
async def shipment_unpost_page(
    shipment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    await csrf_check(request)
    doc = sales_service.unpost_shipment(db, shipment_id, user=user)
    set_flash(request, "success", f"Проведение документа {doc.number} отменено.")
    return RedirectResponse(f"/shipments/{doc.id}", status_code=303)


@router.post("/shipments/{shipment_id}/cancel-page")
async def shipment_cancel_page(
    shipment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    await csrf_check(request)
    doc = sales_service.cancel_shipment(db, shipment_id, user=user)
    set_flash(request, "warning", f"Документ {doc.number} отменён.")
    return RedirectResponse("/shipments", status_code=303)


# --- Перемещения ----------------------------------------------------------------

def _transfer_lines_from_form(form) -> list[SimpleNamespace]:
    lines = []
    for nid, qty_ in zip(form.getlist("nomenclature_id"), form.getlist("qty")):
        nomenclature_id = parse_int(nid)
        if nomenclature_id is None:
            continue
        lines.append(
            SimpleNamespace(
                nomenclature_id=nomenclature_id,
                qty=parse_decimal_str(qty_, "количество"),
            )
        )
    return lines


async def _transfer_data(request: Request, *, with_version: bool) -> SimpleNamespace:
    form = await request.form()
    return SimpleNamespace(
        doc_date=parse_date(form.get("doc_date"), "дата документа"),
        from_warehouse_id=parse_int(form.get("from_warehouse_id")),
        to_warehouse_id=parse_int(form.get("to_warehouse_id")),
        comment=str(form.get("comment") or "").strip(),
        lines=_transfer_lines_from_form(form),
        version=parse_int(form.get("version")) if with_version else None,
    )


def _transfer_line_rows(db: Session, doc_id: int) -> list[dict]:
    rows = []
    for line in db.scalars(
        select(TransferLine).where(TransferLine.transfer_id == doc_id).order_by(TransferLine.id)
    ):
        nom = db.get(Nomenclature, line.nomenclature_id)
        rows.append(
            {
                "nomenclature_id": line.nomenclature_id,
                "name": nom.name if nom else f"#{line.nomenclature_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "qty": dec_qty(line.qty),
                "unit_cost": dec_cost(line.unit_cost),
                "amount": dec_money(line.amount),
            }
        )
    return rows


@router.get("/transfers")
def transfers_list(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.view")),
):
    items = wa_service.list_transfers(db, user=user, status=status, q=None)
    return templates.TemplateResponse(
        request,
        "transfers/list.html",
        {
            "items": items,
            "status": status or "",
            "badge": STATUS_BADGE,
            "can_manage": "transfers.manage" in caps_of(user.role),
        },
    )


@router.get("/transfers/new")
def transfer_new_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    nomens = core_service.list_nomenclature(
        db, user=user, type_=None, q=None, active=True, context="options"
    )
    return templates.TemplateResponse(
        request,
        "transfers/card.html",
        {
            "doc": None,
            "lines": [
                {"nomenclature_id": None, "name": "", "sku": "", "unit": "", "qty": ""}
            ],
            "warehouses": allowed_warehouses(db, user),
            "nomens": nomens,
            "editable": True,
            "today": date.today().isoformat(),
            "version": None,
            "badge": STATUS_BADGE,
            "can_post": False,
            "can_unpost": False,
            "can_cancel": False,
        },
    )


@router.post("/transfers/new/save")
async def transfer_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    await csrf_check(request)
    data = await _transfer_data(request, with_version=False)
    doc = wa_service.create_transfer(db, data, user=user)
    set_flash(request, "success", f"Черновик перемещения {doc.number} сохранён.")
    return RedirectResponse(f"/transfers/{doc.id}", status_code=303)


@router.get("/transfers/{transfer_id}")
def transfer_card_page(
    transfer_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.view")),
):
    doc = wa_service.get_transfer(db, transfer_id)
    caps = caps_of(user.role)
    is_draft = doc.status == DocStatus.DRAFT.value
    editable = is_draft and "transfers.manage" in caps
    nomens = core_service.list_nomenclature(
        db, user=user, type_=None, q=None, active=True, context="options"
    )
    out = {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date,
        "from_warehouse_id": doc.from_warehouse_id,
        "to_warehouse_id": doc.to_warehouse_id,
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment or "",
        "posted_at": doc.posted_at,
    }
    return templates.TemplateResponse(
        request,
        "transfers/card.html",
        {
            "doc": out,
            "lines": _transfer_line_rows(db, doc.id),
            "warehouses": allowed_warehouses(db, user),
            "nomens": nomens,
            "editable": editable,
            "today": date.today().isoformat(),
            "version": doc.version,
            "badge": STATUS_BADGE,
            "can_post": is_draft and "transfers.post" in caps,
            "can_unpost": doc.status == DocStatus.POSTED.value and "doc.unpost" in caps,
            "can_cancel": is_draft and "transfers.manage" in caps,
        },
    )


@router.post("/transfers/{transfer_id}/save")
async def transfer_save_page(
    transfer_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    await csrf_check(request)
    data = await _transfer_data(request, with_version=True)
    doc = wa_service.update_transfer(db, transfer_id, data, user=user)
    set_flash(request, "success", f"Черновик перемещения {doc.number} сохранён.")
    return RedirectResponse(f"/transfers/{doc.id}", status_code=303)


@router.post("/transfers/{transfer_id}/post-page")
async def transfer_post_page(
    transfer_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.post")),
):
    await csrf_check(request)
    doc = wa_service.post_transfer(db, transfer_id, user=user)
    set_flash(request, "success", f"Документ {doc.number} проведён.")
    return RedirectResponse(f"/transfers/{doc.id}", status_code=303)


@router.post("/transfers/{transfer_id}/unpost-page")
async def transfer_unpost_page(
    transfer_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    await csrf_check(request)
    doc = wa_service.unpost_transfer(db, transfer_id, user=user)
    set_flash(request, "success", f"Проведение документа {doc.number} отменено.")
    return RedirectResponse(f"/transfers/{doc.id}", status_code=303)


@router.post("/transfers/{transfer_id}/cancel-page")
async def transfer_cancel_page(
    transfer_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    await csrf_check(request)
    doc = wa_service.cancel_transfer(db, transfer_id, user=user)
    set_flash(request, "warning", f"Документ {doc.number} отменён.")
    return RedirectResponse("/transfers", status_code=303)


# --- Инвентаризация ---------------------------------------------------------------

def _adjustment_lines_from_form(form) -> list[SimpleNamespace]:
    lines = []
    for nid, fact, cost in zip(
        form.getlist("nomenclature_id"), form.getlist("fact_qty"), form.getlist("unit_cost")
    ):
        nomenclature_id = parse_int(nid)
        if nomenclature_id is None:
            continue
        cost_s = str(cost).strip() if cost is not None else ""
        lines.append(
            SimpleNamespace(
                nomenclature_id=nomenclature_id,
                fact_qty=parse_decimal_str(fact, "фактическое количество"),
                unit_cost=parse_decimal_str(cost_s, "цена оприходования") if cost_s else None,
            )
        )
    return lines


async def _adjustment_data(request: Request) -> SimpleNamespace:
    form = await request.form()
    return SimpleNamespace(
        doc_date=parse_date(form.get("doc_date"), "дата документа"),
        warehouse_id=parse_int(form.get("warehouse_id")),
        comment=str(form.get("comment") or "").strip(),
        lines=_adjustment_lines_from_form(form),
        version=parse_int(form.get("version")),
    )


def _adjustment_line_rows(db: Session, doc_id: int) -> list[dict]:
    rows = []
    for line in db.scalars(
        select(AdjustmentLine)
        .where(AdjustmentLine.adjustment_id == doc_id)
        .order_by(AdjustmentLine.id)
    ):
        nom = db.get(Nomenclature, line.nomenclature_id)
        rows.append(
            {
                "nomenclature_id": line.nomenclature_id,
                "name": nom.name if nom else f"#{line.nomenclature_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "book_qty": dec_qty(line.book_qty),
                "fact_qty": dec_qty(line.fact_qty),
                "diff_qty": dec_qty(line.diff_qty),
                "unit_cost": dec_cost(line.unit_cost),
                "amount": dec_money(line.amount),
            }
        )
    return rows


@router.get("/adjustments")
def adjustments_list(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.view")),
):
    items = wa_service.list_adjustments(db, user=user, status=status, q=None)
    return templates.TemplateResponse(
        request,
        "adjustments/list.html",
        {
            "items": items,
            "status": status or "",
            "badge": STATUS_BADGE,
            "can_manage": "adjustments.manage" in caps_of(user.role),
        },
    )


@router.get("/adjustments/new")
def adjustment_new_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.manage")),
):
    nomens = core_service.list_nomenclature(
        db, user=user, type_=None, q=None, active=True, context="options"
    )
    return templates.TemplateResponse(
        request,
        "adjustments/card.html",
        {
            "doc": None,
            "lines": [
                {
                    "nomenclature_id": None,
                    "name": "",
                    "sku": "",
                    "unit": "",
                    "book_qty": "",
                    "fact_qty": "",
                    "diff_qty": "",
                    "unit_cost": "",
                    "amount": "",
                }
            ],
            "warehouses": allowed_warehouses(db, user),
            "nomens": nomens,
            "editable": True,
            "today": date.today().isoformat(),
            "version": None,
            "badge": STATUS_BADGE,
            "can_post": False,
            "can_unpost": False,
            "can_cancel": False,
        },
    )


@router.post("/adjustments/new/save")
async def adjustment_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.manage")),
):
    await csrf_check(request)
    data = await _adjustment_data(request)
    doc = wa_service.create_adjustment(db, data, user=user)
    set_flash(request, "success", f"Черновик инвентаризации {doc.number} сохранён.")
    return RedirectResponse(f"/adjustments/{doc.id}", status_code=303)


@router.post("/adjustments/{adjustment_id}/save")
async def adjustment_update_page(
    adjustment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.manage")),
):
    await csrf_check(request)
    data = await _adjustment_data(request)
    doc = wa_service.update_adjustment(db, adjustment_id, data, user=user)
    set_flash(request, "success", f"Черновик инвентаризации {doc.number} сохранён.")
    return RedirectResponse(f"/adjustments/{doc.id}", status_code=303)


@router.get("/adjustments/{adjustment_id}")
def adjustment_card_page(
    adjustment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.view")),
):
    doc = wa_service.get_adjustment(db, adjustment_id)
    caps = caps_of(user.role)
    is_draft = doc.status == DocStatus.DRAFT.value
    editable = is_draft and "adjustments.manage" in caps
    nomens = core_service.list_nomenclature(
        db, user=user, type_=None, q=None, active=True, context="options"
    )
    out = {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date,
        "warehouse_id": doc.warehouse_id,
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment or "",
        "posted_at": doc.posted_at,
    }
    return templates.TemplateResponse(
        request,
        "adjustments/card.html",
        {
            "doc": out,
            "lines": _adjustment_line_rows(db, doc.id),
            "warehouses": allowed_warehouses(db, user),
            "nomens": nomens,
            "editable": editable,
            "today": date.today().isoformat(),
            "version": doc.version,
            "badge": STATUS_BADGE,
            "can_post": is_draft and "adjustments.post" in caps,
            "can_unpost": doc.status == DocStatus.POSTED.value and "doc.unpost" in caps,
            "can_cancel": is_draft and "adjustments.manage" in caps,
        },
    )


@router.post("/adjustments/{adjustment_id}/post-page")
async def adjustment_post_page(
    adjustment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.post")),
):
    await csrf_check(request)
    doc = wa_service.post_adjustment(db, adjustment_id, user=user)
    set_flash(request, "success", f"Документ {doc.number} проведён.")
    return RedirectResponse(f"/adjustments/{doc.id}", status_code=303)


@router.post("/adjustments/{adjustment_id}/unpost-page")
async def adjustment_unpost_page(
    adjustment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    await csrf_check(request)
    doc = wa_service.unpost_adjustment(db, adjustment_id, user=user)
    set_flash(request, "success", f"Проведение документа {doc.number} отменено.")
    return RedirectResponse(f"/adjustments/{doc.id}", status_code=303)


@router.post("/adjustments/{adjustment_id}/cancel-page")
async def adjustment_cancel_page(
    adjustment_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.manage")),
):
    await csrf_check(request)
    doc = wa_service.cancel_adjustment(db, adjustment_id, user=user)
    set_flash(request, "warning", f"Документ {doc.number} отменён.")
    return RedirectResponse("/adjustments", status_code=303)


# --- Админка: пользователи (FR-42) -----------------------------------------------

@router.get("/admin/users")
def admin_users_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("users.manage")),
):
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "users": core_service.list_users(db),
            "roles": [{"value": r.value, "title": ROLE_RU_LABELS[r.value]} for r in Role],
        },
    )


ROLE_RU_LABELS = {
    Role.ADMIN.value: "Администратор",
    Role.PURCHASER.value: "Закупщик",
    Role.STOREKEEPER.value: "Кладовщик",
    Role.PRODUCTION.value: "Производственник",
    Role.SALES.value: "Продажник",
    Role.DIRECTOR.value: "Руководитель",
}


@router.post("/admin/users/{user_id}/update")
async def admin_user_update_page(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("users.manage")),
):
    await csrf_check(request)
    form = await request.form()
    full_name = str(form.get("full_name") or "").strip()
    data = SimpleNamespace(
        role=str(form.get("role") or "").strip() or None,
        full_name=full_name or None,
        is_active=str(form.get("is_active") or "").strip() in {"1", "on", "true", "yes"},
    )
    target = core_service.update_user(db, user_id, data, user=user)
    set_flash(
        request,
        "success",
        f"Пользователь {target.login} обновлён."
        + ("" if target.is_active else " Учетная запись заблокирована."),
    )
    return RedirectResponse("/admin/users", status_code=303)


# --- Админка: аудит (FR-43) -------------------------------------------------------

@router.get("/admin/audit")
def admin_audit_page(
    request: Request,
    user_id: int | None = None,
    action: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("audit.view.all", "audit.view")),
):
    """Журнал действий (как API admin/router.get_audit, но для HTML).
    Детали видит только audit.view.all; руководителю — скрыты (§4.2 «П»)."""
    see_details = has_cap(user.role, "audit.view.all")
    stmt = select(AuditLog)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    rows = db.scalars(
        stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(200)
    ).all()
    users = {u.id: (u.login, u.full_name) for u in db.scalars(select(User)).all()}
    items = []
    for row in rows:
        login, full_name = users.get(row.user_id, (None, None))
        items.append(
            {
                "created_at": row.created_at,
                "user_login": login,
                "user_name": full_name,
                "action": row.action,
                "entity_type": ENTITY_TYPE_RU.get(row.entity_type, row.entity_type),
                "entity_id": row.entity_id,
                "failed": row.action.endswith("_FAILED"),
                "details": row.details if see_details else None,
            }
        )
    actions = sorted(set(db.scalars(select(AuditLog.action).distinct()).all()))
    return templates.TemplateResponse(
        request,
        "admin/audit.html",
        {
            "items": items,
            "actions": actions,
            "users": core_service.list_users(db),
            "user_id": user_id,
            "action": action or "",
            "see_details": see_details,
        },
    )


# --- Сброс демо (FR-45) ------------------------------------------------------------

@router.post("/demo/reset-page")
async def demo_reset_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("demo.reset")),
):
    await csrf_check(request)
    reset_demo(db)
    db.commit()
    set_flash(request, "success", "Демо сброшено.")
    return RedirectResponse("/", status_code=303)
