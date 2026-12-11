"""Поступления: /api/v1/receipts (spec.md §10.4).

Права: view — закупщик/кладовщик/админ/руководитель;
manage/post — закупщик/кладовщик/админ; unpost — только админ.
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
from .schemas import ReceiptCreate, ReceiptUpdate

router = APIRouter(prefix="/receipts", tags=["receipts"])


@router.get("")
def list_receipts(
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.view")),
):
    return {"items": service.list_receipts(db, user=user, status=status, q=q)}


@router.post("", status_code=201)
def create_receipt(
    data: ReceiptCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    doc = service.create_receipt(db, data, user=user)
    return service.receipt_out(db, doc, user=user)


@router.get("/{receipt_id}")
def get_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.view")),
):
    doc = service.get_receipt(db, receipt_id)
    return service.receipt_out(db, doc, user=user)


@router.patch("/{receipt_id}")
def update_receipt(
    receipt_id: int,
    data: ReceiptUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    doc = service.update_receipt(db, receipt_id, data, user=user)
    return service.receipt_out(db, doc, user=user)


@router.post("/{receipt_id}/post")
def post_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.post")),
):
    try:
        doc = service.post_receipt(db, receipt_id, user=user)
    except Exception as exc:
        log_failure_after_rollback(
            db,
            user_id=user.id,
            action="DOC_POST_FAILED",
            entity_type="receipt",
            entity_id=receipt_id,
            details=_error_details(exc),
        )
        raise
    return service.receipt_out(db, doc, user=user)


@router.post("/{receipt_id}/unpost")
def unpost_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    try:
        doc = service.unpost_receipt(db, receipt_id, user=user)
    except Exception as exc:
        log_failure_after_rollback(
            db,
            user_id=user.id,
            action="DOC_UNPOST_FAILED",
            entity_type="receipt",
            entity_id=receipt_id,
            details=_error_details(exc),
        )
        raise
    return service.receipt_out(db, doc, user=user)


@router.post("/{receipt_id}/cancel")
def cancel_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    doc = service.cancel_receipt(db, receipt_id, user=user)
    return service.receipt_out(db, doc, user=user)


@router.delete("/{receipt_id}", status_code=204)
def delete_receipt_draft(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("receipts.manage")),
):
    """Удаление черновика = мягкая отмена (§9.1: документы не удаляются физически)."""
    service.cancel_receipt(db, receipt_id, user=user)
    return Response(status_code=204)


def _error_details(exc: Exception) -> dict:
    """Детали ошибки для аудита (без внутренностей)."""
    if isinstance(exc, AppError):
        return {"code": exc.code, "message": exc.message}
    return {"code": "INTERNAL_ERROR", "message": "Внутренняя ошибка проведения."}
