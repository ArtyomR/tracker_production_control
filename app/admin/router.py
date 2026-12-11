"""Администрирование: журнал аудита и сброс демо (spec.md FR-43..FR-45).

Аудит append-only: только просмотр. Директору — «П» без денежных деталей.
Сброс демо — только администратор.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.deps import require, require_any
from ..auth.permissions import has_cap
from ..db import get_db
from ..models import AuditLog, User
from ..seed import reset_demo
from ..types import utcnow

router = APIRouter(tags=["admin"])


@router.get("/audit")
def get_audit(
    user_id: int | None = None,
    action: str | None = None,
    entity_type: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("audit.view.all", "audit.view")),
):
    """Журнал действий: кто, когда, что, результат (FR-43, BR-20). Только чтение."""
    see_details = has_cap(user.role, "audit.view.all")
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if action is not None:
        stmt = stmt.where(AuditLog.action == action)
    if entity_type is not None:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    rows = db.scalars(stmt.limit(limit).offset(offset)).all()
    users = {u.id: (u.login, u.full_name) for u in db.scalars(select(User)).all()}
    items = []
    for row in rows:
        login, full_name = users.get(row.user_id, (None, None))
        items.append(
            {
                "id": row.id,
                "created_at": row.created_at.isoformat(timespec="seconds"),
                "user_id": row.user_id,
                "user_login": login,
                "user_name": full_name,
                "action": row.action,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "details": row.details if see_details else None,
            }
        )
    return {"items": items}


@router.post("/demo/reset")
def post_demo_reset(
    db: Session = Depends(get_db),
    user: User = Depends(require("demo.reset")),
):
    """Сброс демо: возврат тестовых данных к исходному состоянию (FR-45)."""
    reset_demo(db)
    db.commit()
    return {"ok": True, "reset_at": utcnow().isoformat(timespec="seconds")}
