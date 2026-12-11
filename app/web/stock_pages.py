"""Страницы склада: остатки /stock и история движений /stock/movements
(spec.md §5.2, §11.2). Данные — напрямую из warehouse.service, денежные
колонки рендерятся по can_see_field (BR-09/BR-11: поле вне allow-list
не попадает в HTML вообще).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.deps import require, require_any
from ..auth.permissions import can_see_field
from ..core import service as core_service
from ..db import get_db
from ..models import User, Warehouse
from ..templating import templates
from ..types import MOVEMENT_TYPE_RU
from ..warehouse import service as warehouse_service
from ..warehouse.service import ROLE_WAREHOUSE_SCOPES

router = APIRouter()

# Подписи типов документов для фильтра и колонки «Документ» (страница движений).
DOC_TYPE_RU = {
    "OPENING": "Ввод остатков",
    "RECEIPT": "Поступление",
    "PRODUCTION": "Выпуск",
    "SHIPMENT": "Отгрузка",
    "TRANSFER": "Перемещение",
    "ADJUSTMENT": "Инвентаризация",
    "TASK": "Задание",
}


def allowed_warehouses(db: Session, user: User) -> list[Warehouse]:
    """Склады, разрешённые роли по ROLE_WAREHOUSE_SCOPES (§4.3, AC-08)."""
    allowed_types = ROLE_WAREHOUSE_SCOPES.get(user.role, set())
    return list(
        db.scalars(
            select(Warehouse)
            .where(Warehouse.type.in_(allowed_types), Warehouse.is_active == True)  # noqa: E712
            .order_by(Warehouse.id)
        ).all()
    )


@router.get("/stock")
def stock_page(
    request: Request,
    warehouse_id: int | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("stock.view.materials", "stock.view.workshop", "stock.view.products")
    ),
):
    rows = warehouse_service.list_stock(
        db, user=user, warehouse_id=warehouse_id, type_=None, q=q
    )
    return templates.TemplateResponse(
        request,
        "stock/list.html",
        {
            "rows": rows,
            "warehouses": allowed_warehouses(db, user),
            "warehouse_id": warehouse_id,
            "q": q or "",
            "see_cost": can_see_field(user.role, "stock", "avg_cost"),
            "see_value": can_see_field(user.role, "stock", "value"),
        },
    )


@router.get("/stock/movements")
def movements_page(
    request: Request,
    nomenclature_id: int | None = None,
    movement_type: str | None = None,
    doc_type: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("stock.movements.view")),
):
    rows = warehouse_service.list_movements(
        db,
        user=user,
        nomenclature_id=nomenclature_id,
        warehouse_id=None,
        doc_type=doc_type,
        limit=200,
        offset=0,
    )
    if movement_type and movement_type in MOVEMENT_TYPE_RU:
        rows = [m for m in rows if m["movement_type"] == movement_type]
    options = core_service.list_nomenclature(
        db, user=user, type_=None, q=None, active=None, context="options"
    )
    return templates.TemplateResponse(
        request,
        "stock/movements.html",
        {
            "rows": rows,
            "options": options,
            "nomenclature_id": nomenclature_id,
            "movement_type": movement_type or "",
            "doc_type": doc_type or "",
            "movement_types": MOVEMENT_TYPE_RU,
            "doc_types": DOC_TYPE_RU,
            "see_cost": can_see_field(user.role, "movement", "unit_cost"),
            "see_total": can_see_field(user.role, "movement", "total_cost"),
        },
    )
