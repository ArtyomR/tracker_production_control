"""Страницы производства: спецификации, выпуски продукции, канбан (spec.md
§5.3, §6.3, §6.7, §11.2–11.3, §13 шаг 2).

Паттерны — как в receipt_pages.py: server-rendered формы, POST на
страницы-роуты (CSRF), вызов сервисов production.service/kanban напрямую;
ошибки AppError обрабатывает глобальный обработчик main.py (flash +
возврат назад). Денежные поля — только если они есть в сериализации
роли (BR-09/BR-11: поле вне allow-list в HTML не попадает вообще).
Проведённый выпуск — read-only (BR-05, §11.3).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.deps import csrf_check, require, require_any
from ..auth.permissions import can_see_field, caps_of
from ..core import service as core_service
from ..db import get_db
from ..models import Nomenclature, ProductionTask, Specification, User, Warehouse
from ..production import kanban as kanban_service
from ..production import service as production_service
from ..production.schemas import TaskCreate
from ..templating import templates
from ..types import DocStatus, NomenclatureType, Role, SpecStatus, WarehouseType
from .forms import parse_date, parse_decimal_str, parse_int
from .pages import set_flash

router = APIRouter()

# Подписи кнопок переходов на карточке канбана (FR-36).
TRANSITION_LABELS = {
    "READY": "Готово к производству",
    "IN_WORK": "В работу",
    "RELEASED": "Выпустить",
    "SHIPPED": "Отгружено",
    "CANCELLED": "Отменить",
}


# --- Вспомогательные ----------------------------------------------------------

def _materials_warehouse(db: Session) -> Warehouse | None:
    return db.scalars(
        select(Warehouse).where(Warehouse.type == WarehouseType.MATERIALS.value)
    ).first()


def _active_specifications(db: Session) -> list[Specification]:
    return list(
        db.scalars(
            select(Specification)
            .where(Specification.status == SpecStatus.ACTIVE.value)
            .order_by(Specification.id)
        ).all()
    )


def _spec_choices(db: Session) -> list[dict]:
    return [
        {"id": s.id, "label": f"{s.name} v{s.version}", "product_id": s.product_id}
        for s in _active_specifications(db)
    ]


def _source_warehouses(db: Session) -> list[Warehouse]:
    """Склады списания: материалы и производственный цех (BR-17)."""
    return [
        w
        for w in core_service.list_warehouses(db)
        if w.type in (WarehouseType.MATERIALS.value, WarehouseType.WORKSHOP.value)
        and w.is_active
    ]


def _finished_warehouses(db: Session) -> list[Warehouse]:
    return [
        w
        for w in core_service.list_warehouses(db)
        if w.type == WarehouseType.FINISHED.value and w.is_active
    ]


def _products_options(db: Session, user: User) -> list[Nomenclature]:
    return core_service.list_nomenclature(
        db, user=user, type_=NomenclatureType.PRODUCT.value, q=None, active=True,
        context="options",
    )


def _materials_options(db: Session, user: User) -> list[Nomenclature]:
    return core_service.list_nomenclature(
        db, user=user, type_=NomenclatureType.MATERIAL.value, q=None, active=True,
        context="options",
    )


def _spec_items_from_form(form) -> list[SimpleNamespace]:
    """Строки состава спецификации: material_id + qty (норма на единицу)."""
    items: list[SimpleNamespace] = []
    for raw_id, raw_qty in zip(form.getlist("material_id"), form.getlist("qty")):
        material_id = parse_int(raw_id)
        if material_id is None:
            continue  # пустая строка таблицы
        items.append(
            SimpleNamespace(
                material_id=material_id,
                qty_per_unit=parse_decimal_str(raw_qty, "норма"),
            )
        )
    return items


async def _production_data_from_form(request: Request) -> SimpleNamespace:
    """Шапка выпуска из HTML-формы → объект для сервисов."""
    form = await request.form()
    return SimpleNamespace(
        doc_date=parse_date(form.get("doc_date"), "дата документа"),
        specification_id=parse_int(form.get("specification_id")),
        qty=parse_decimal_str(form.get("qty"), "количество"),
        source_warehouse_id=parse_int(form.get("source_warehouse_id")),
        target_warehouse_id=parse_int(form.get("target_warehouse_id")),
        comment=str(form.get("comment") or "").strip(),
        version=parse_int(form.get("version")),
    )


# --- Спецификации ---------------------------------------------------------------

@router.get("/specifications")
def specifications_list(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("specifications.view")),
):
    items = production_service.list_specifications(db, user=user)
    # Индикатор доступности сырья (§5.3/§8.1) для активных спецификаций.
    max_prod: dict[int, Decimal] = {}
    wh = _materials_warehouse(db)
    if wh is not None:
        for item in items:
            if item["status"] != SpecStatus.ACTIVE.value:
                continue
            spec = production_service.get_specification(db, item["id"])
            max_prod[item["id"]] = production_service.max_producible(db, spec, wh.id)
    return templates.TemplateResponse(
        request,
        "specifications/list.html",
        {
            "items": items,
            "max_prod": max_prod,
            "can_manage": "specifications.manage" in caps_of(user.role),
        },
    )


@router.get("/specifications/{specification_id}")
def specification_card_page(
    specification_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("specifications.view")),
):
    spec = production_service.get_specification(db, specification_id)
    out = production_service.specification_out(db, spec, user=user)
    caps = caps_of(user.role)
    can_manage = "specifications.manage" in caps
    can_create_production = "productions.manage" in caps
    max_prod = None
    wh = _materials_warehouse(db)
    if wh is not None and spec.status == SpecStatus.ACTIVE.value:
        max_prod = production_service.max_producible(db, spec, wh.id)
    return templates.TemplateResponse(
        request,
        "specifications/card.html",
        {
            "spec": out,
            "materials": _materials_options(db, user) if can_manage else [],
            "can_manage": can_manage,
            "can_create_production": can_create_production,
            "max_prod": max_prod,
            "in_use": production_service.spec_in_use(db, spec.id),
        },
    )


@router.post("/specifications/{specification_id}/save")
async def specification_save_page(
    specification_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("specifications.manage")),
):
    await csrf_check(request)
    form = await request.form()
    items = _spec_items_from_form(form)
    name = str(form.get("name") or "").strip()
    data = SimpleNamespace(name=name or None, items=items, status=None)
    result = production_service.update_specification(db, specification_id, data, user=user)
    if result.id != specification_id:
        # FR-04: состав использованной спецификации → новая версия
        set_flash(request, "success", f"Создана версия {result.version}.")
    else:
        set_flash(request, "success", f"Состав спецификации сохранён (v{result.version}).")
    return RedirectResponse(f"/specifications/{result.id}", status_code=303)


@router.post("/specifications/{specification_id}/new-version")
async def specification_new_version_page(
    specification_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("specifications.manage")),
):
    await csrf_check(request)
    spec = production_service.create_new_version(db, specification_id, user=user)
    set_flash(request, "success", f"Создана версия {spec.version}.")
    return RedirectResponse(f"/specifications/{spec.id}", status_code=303)


# --- Выпуски продукции -----------------------------------------------------------

@router.get("/productions")
def productions_list(
    request: Request,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("productions.view")),
):
    items = production_service.list_productions(db, user=user, status=status, q=None)
    return templates.TemplateResponse(
        request,
        "productions/list.html",
        {
            "items": items,
            "status": status or "",
            "can_manage": "productions.manage" in caps_of(user.role),
            "see_total": can_see_field(user.role, "production", "total_cost"),
        },
    )


@router.get("/productions/new")
def production_new_page(
    request: Request,
    specification_id: int | None = None,
    qty: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    """Новый выпуск; prefill из query (например, из карточки спецификации)."""
    prefill_qty = None
    if qty is not None:
        prefill_qty = parse_decimal_str(qty, "количество")
    demand = None
    if specification_id is not None:
        spec = production_service.get_specification(db, specification_id)
        wh = _source_warehouses(db)
        if wh:
            demand = production_service.availability_out(
                db, spec, wh[0].id, user=user,
                qty=Decimal(prefill_qty) if prefill_qty else Decimal(1),
            )
    return templates.TemplateResponse(
        request,
        "productions/card.html",
        {
            "doc": None,
            "lines": [],
            "specifications": _spec_choices(db),
            "source_warehouses": _source_warehouses(db),
            "finished_warehouses": _finished_warehouses(db),
            "editable": True,
            "today": date.today().isoformat(),
            "version": None,
            "prefill_specification_id": specification_id,
            "prefill_qty": prefill_qty,
            "demand": demand,
            "can_post": False,
            "can_unpost": False,
            "can_cancel": False,
            "can_print": "print.production" in caps_of(user.role),
            "see_cost": can_see_field(user.role, "production", "unit_cost"),
            "see_amount": can_see_field(user.role, "production", "amount"),
        },
    )


@router.post("/productions/new/save")
async def production_create_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    await csrf_check(request)
    data = await _production_data_from_form(request)
    doc = production_service.create_production(db, data, user=user)
    set_flash(request, "success", f"Черновик выпуска {doc.number} сохранён.")
    return RedirectResponse(f"/productions/{doc.id}", status_code=303)


@router.get("/productions/{production_id}")
def production_card_page(
    production_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("productions.view")),
):
    doc = production_service.get_production(db, production_id)
    out = production_service.production_out(db, doc, user=user)
    caps = caps_of(user.role)
    is_draft = doc.status == DocStatus.DRAFT.value
    editable = is_draft and "productions.manage" in caps
    demand = None
    if is_draft:
        # Начальная таблица потребности (пересчёт по change/input — htmx).
        demand = production_service.availability_out(
            db,
            production_service.get_specification(db, doc.specification_id),
            doc.source_warehouse_id,
            user=user,
            qty=doc.qty,
        )
    return templates.TemplateResponse(
        request,
        "productions/card.html",
        {
            "doc": out,
            "lines": out["lines"],
            "specifications": _spec_choices(db),
            "source_warehouses": _source_warehouses(db),
            "finished_warehouses": _finished_warehouses(db),
            "editable": editable,
            "today": date.today().isoformat(),
            "version": doc.version,
            "prefill_specification_id": None,
            "prefill_qty": None,
            "demand": demand,
            "can_post": is_draft and "productions.post" in caps,
            "can_unpost": doc.status == DocStatus.POSTED.value and "doc.unpost" in caps,
            "can_cancel": is_draft and "productions.manage" in caps,
            "can_print": "print.production" in caps,
            "see_cost": can_see_field(user.role, "production", "unit_cost"),
            "see_amount": can_see_field(user.role, "production", "amount"),
        },
    )


@router.post("/productions/{production_id}/save")
async def production_save_page(
    production_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    await csrf_check(request)
    data = await _production_data_from_form(request)
    doc = production_service.update_production(db, production_id, data, user=user)
    set_flash(request, "success", f"Черновик выпуска {doc.number} сохранён.")
    return RedirectResponse(f"/productions/{doc.id}", status_code=303)


@router.post("/productions/{production_id}/post-page")
async def production_post_page(
    production_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.post")),
):
    await csrf_check(request)
    doc = production_service.post_production(db, production_id, user=user)
    set_flash(request, "success", f"Выпуск {doc.number} проведён.")
    return RedirectResponse(f"/productions/{doc.id}", status_code=303)


@router.post("/productions/{production_id}/unpost-page")
async def production_unpost_page(
    production_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    await csrf_check(request)
    doc = production_service.unpost_production(db, production_id, user=user)
    set_flash(request, "success", f"Проведение выпуска {doc.number} отменено.")
    return RedirectResponse(f"/productions/{doc.id}", status_code=303)


@router.post("/productions/{production_id}/cancel-page")
async def production_cancel_page(
    production_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    await csrf_check(request)
    doc = production_service.cancel_production(db, production_id, user=user)
    set_flash(request, "warning", f"Выпуск {doc.number} отменён.")
    return RedirectResponse("/productions", status_code=303)


# --- HTMX-партиал: таблица потребности (FR-14, §11.3) ----------------------------

@router.get("/partials/demand")
def demand_partial(
    request: Request,
    specification_id: int | None = None,
    qty: str | None = None,
    source_warehouse_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("specifications.availability", "productions.view")),
):
    """Пересчет потребности «на лету» из карточки выпуска (htmx GET).

    Деньги в данных появляются только у ролей с правом (BR-11) — колонки
    рендерятся по фактическому наличию полей. Пустые поля формы (спецификация
    еще не выбрана) дают подсказку вместо ошибки.
    """
    if not specification_id or not source_warehouse_id:
        return templates.TemplateResponse(
            request, "partials/demand_table.html", {"data": None}
        )
    spec = production_service.get_specification(db, specification_id)
    qty_dec = Decimal(parse_decimal_str(qty if qty is not None else "0", "количество"))
    data = production_service.availability_out(
        db, spec, source_warehouse_id, user=user, qty=qty_dec
    )
    return templates.TemplateResponse(
        request, "partials/demand_table.html", {"data": data}
    )


# --- Канбан (FR-34..FR-38, §12.7) -------------------------------------------------

@router.get("/kanban")
def kanban_page(
    request: Request,
    cancelled: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("kanban.view")),
):
    show_cancelled = cancelled == "1"
    board = kanban_service.board(db, user=user, include_cancelled=show_cancelled)
    # Объекты заданий — для allowed_transitions (board возвращает только dict).
    tasks = db.scalars(select(ProductionTask).order_by(ProductionTask.id)).all()
    transitions = {
        task.id: kanban_service.allowed_transitions(task, user.role) for task in tasks
    }
    can_drag = user.role in {Role.ADMIN.value, Role.PRODUCTION.value, Role.SALES.value}
    can_create = "tasks.create" in caps_of(user.role)
    products: list[Nomenclature] = []
    assignees: list[User] = []
    if can_create:
        products = _products_options(db, user)
        assignees = [
            u
            for u in core_service.list_users(db)
            if u.role == Role.PRODUCTION.value and u.is_active
        ]
    return templates.TemplateResponse(
        request,
        "kanban.html",
        {
            "board": board,
            "transitions": transitions,
            "transition_labels": TRANSITION_LABELS,
            "show_cancelled": show_cancelled,
            "can_drag": can_drag,
            "can_create": can_create,
            "can_ship": "shipments.manage" in caps_of(user.role),
            "products": products,
            "specifications": _spec_choices(db),
            "assignees": assignees,
        },
    )


@router.post("/kanban/create-task")
async def kanban_create_task_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("tasks.create")),
):
    await csrf_check(request)
    form = await request.form()
    data = TaskCreate(
        product_id=parse_int(form.get("product_id")),
        specification_id=parse_int(form.get("specification_id")),
        qty=parse_decimal_str(form.get("qty"), "количество"),
        due_date=parse_date(form.get("due_date"), "срок"),
        assignee_id=parse_int(form.get("assignee_id")),
    )
    task = kanban_service.create_task(db, data, user=user)
    set_flash(request, "success", f"Задание {task.number} создано.")
    return RedirectResponse("/kanban", status_code=303)
