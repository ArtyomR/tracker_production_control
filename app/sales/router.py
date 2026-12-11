"""Отгрузки: /api/v1/shipments (spec.md §10.4).

Права: view — продажник/кладовщик/админ/руководитель;
manage/post — продажник/кладовщик/админ; unpost — только админ.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ..audit import log_failure_after_rollback
from ..auth.deps import require
from ..db import get_db
from ..errors import AppError
from ..models import User
from . import service
from .schemas import ShipmentCreate, ShipmentUpdate

router = APIRouter(prefix="/shipments", tags=["shipments"])


@router.get("")
def list_shipments(
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.view")),
):
    return {"items": service.list_shipments(db, user=user, status=status, q=q)}


@router.post("", status_code=201)
def create_shipment(
    data: ShipmentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    doc = service.create_shipment(db, data, user=user)
    return service.shipment_out(db, doc, user=user)


@router.get("/{shipment_id}")
def get_shipment(
    shipment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.view")),
):
    doc = service.get_shipment(db, shipment_id)
    return service.shipment_out(db, doc, user=user)


@router.patch("/{shipment_id}")
def update_shipment(
    shipment_id: int,
    data: ShipmentUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    doc = service.update_shipment(db, shipment_id, data, user=user)
    return service.shipment_out(db, doc, user=user)


@router.post("/{shipment_id}/post")
def post_shipment(
    shipment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.post")),
):
    try:
        doc = service.post_shipment(db, shipment_id, user=user)
    except Exception as exc:
        log_failure_after_rollback(
            db,
            user_id=user.id,
            action="DOC_POST_FAILED",
            entity_type="shipment",
            entity_id=shipment_id,
            details=_error_details(exc),
        )
        raise
    return service.shipment_out(db, doc, user=user)


@router.post("/{shipment_id}/unpost")
def unpost_shipment(
    shipment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    try:
        doc = service.unpost_shipment(db, shipment_id, user=user)
    except Exception as exc:
        log_failure_after_rollback(
            db,
            user_id=user.id,
            action="DOC_UNPOST_FAILED",
            entity_type="shipment",
            entity_id=shipment_id,
            details=_error_details(exc),
        )
        raise
    return service.shipment_out(db, doc, user=user)


@router.post("/{shipment_id}/cancel")
def cancel_shipment(
    shipment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    doc = service.cancel_shipment(db, shipment_id, user=user)
    return service.shipment_out(db, doc, user=user)


@router.delete("/{shipment_id}", status_code=204)
def delete_shipment_draft(
    shipment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("shipments.manage")),
):
    service.cancel_shipment(db, shipment_id, user=user)
    return Response(status_code=204)


def _error_details(exc: Exception) -> dict:
    if isinstance(exc, AppError):
        return {"code": exc.code, "message": exc.message}
    return {"code": "INTERNAL_ERROR", "message": "Внутренняя ошибка проведения."}
