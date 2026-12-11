"""Спецификации, выпуск, доступность, канбан: /api/v1 (spec.md §10.2, §10.4, §10.5)."""
from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.deps import get_current_user, require, require_any
from ..db import get_db
from ..errors import required_field
from ..models import User, Warehouse
from ..types import WarehouseType
from . import kanban, service
from .schemas import (
    ProductionCreate,
    ProductionUpdate,
    SpecificationCreate,
    SpecificationUpdate,
    TaskCreate,
    TaskTransition,
)

router = APIRouter(tags=["production"])


# --- Спецификации -------------------------------------------------------------

@router.get("/specifications")
def get_specifications(
    db: Session = Depends(get_db),
    user: User = Depends(require_any("specifications.view")),
):
    return {"items": service.list_specifications(db, user=user)}


@router.post("/specifications", status_code=201)
def post_specification(
    data: SpecificationCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("specifications.manage")),
):
    spec = service.create_specification(db, data, user=user)
    return service.specification_out(db, spec, user=user)


@router.get("/specifications/{specification_id}")
def get_specification(
    specification_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("specifications.view")),
):
    spec = service.get_specification(db, specification_id)
    return service.specification_out(db, spec, user=user)


@router.patch("/specifications/{specification_id}")
def patch_specification(
    specification_id: int,
    data: SpecificationUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("specifications.manage")),
):
    spec = service.update_specification(db, specification_id, data, user=user)
    return service.specification_out(db, spec, user=user)


@router.post("/specifications/{specification_id}/new-version", status_code=201)
def post_new_version(
    specification_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("specifications.manage")),
):
    spec = service.create_new_version(db, specification_id, user=user)
    return service.specification_out(db, spec, user=user)


@router.get("/specifications/{specification_id}/availability")
def get_availability(
    specification_id: int,
    warehouse_id: int | None = None,
    qty: str | None = Query(default=None, pattern=r"^\d+(\.\d{1,3})?$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("specifications.availability")),
):
    spec = service.get_specification(db, specification_id)
    if warehouse_id is not None:
        wh_id = warehouse_id
    else:
        wh = db.scalars(
            select(Warehouse).where(Warehouse.type == WarehouseType.MATERIALS.value)
        ).first()
        if wh is None:
            raise required_field("склад материалов")
        wh_id = wh.id
    qty_dec = Decimal(qty) if qty is not None else None
    return service.availability_out(db, spec, wh_id, user=user, qty=qty_dec)


# --- Выпуски ------------------------------------------------------------------

@router.get("/productions")
def get_productions(
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("productions.view")),
):
    return {"items": service.list_productions(db, user=user, status=status, q=q)}


@router.post("/productions", status_code=201)
def post_production_create(
    data: ProductionCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    doc = service.create_production(db, data, user=user)
    return service.production_out(db, doc, user=user)


@router.get("/productions/{production_id}")
def get_production(
    production_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_any("productions.view")),
):
    doc = service.get_production(db, production_id)
    return service.production_out(db, doc, user=user)


@router.patch("/productions/{production_id}")
def patch_production(
    production_id: int,
    data: ProductionUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    doc = service.update_production(db, production_id, data, user=user)
    return service.production_out(db, doc, user=user)


@router.post("/productions/{production_id}/post")
def post_production(
    production_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.post")),
):
    doc = service.post_production(db, production_id, user=user)
    return service.production_out(db, doc, user=user)


@router.post("/productions/{production_id}/unpost")
def unpost_production(
    production_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    doc = service.unpost_production(db, production_id, user=user)
    return service.production_out(db, doc, user=user)


@router.post("/productions/{production_id}/cancel")
def cancel_production(
    production_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("productions.manage")),
):
    doc = service.cancel_production(db, production_id, user=user)
    return service.production_out(db, doc, user=user)


# --- Канбан -------------------------------------------------------------------

@router.get("/kanban")
def get_kanban(
    cancelled: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require("kanban.view")),
):
    return kanban.board(db, user=user, include_cancelled=cancelled)


@router.post("/tasks", status_code=201)
def post_task(
    data: TaskCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("tasks.create")),
):
    task = kanban.create_task(db, data, user=user)
    return kanban.task_out(db, task, user=user)


@router.get("/tasks/{task_id}")
def get_task(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("kanban.view")),
):
    task = kanban.get_task(db, task_id)
    out = kanban.task_out(db, task, user=user)
    out["allowed_transitions"] = kanban.allowed_transitions(task, user.role)
    return out


@router.post("/tasks/{task_id}/transition")
def post_task_transition(
    task_id: int,
    data: TaskTransition,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return kanban.transition(db, task_id, data.to, user=user)
