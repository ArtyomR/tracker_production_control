"""Аудит действий пользователей (spec.md FR-43, BR-20).

log_action вызывается ВНУТРИ транзакции операции (атомарно с ней).
При ошибке операции роутер делает db.rollback() (сессия становится чистой),
логирует ошибку той же сессией и делает db.commit() — запись об ошибке
фиксируется отдельной транзакцией на том же соединении (AC-20).
Второе соединение при этом не открывается: BEGIN IMMEDIATE в том же
процессе/потоке на другом соединении конфликтует по блокировке записи.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from .models import AuditLog
from .types import utcnow


def log_action(
    db: Session,
    *,
    user_id: int | None,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    details: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            user_id=user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details,
            created_at=utcnow(),
        )
    )


def log_failure_after_rollback(db: Session, **kwargs) -> None:
    """Запись об ошибке ПОСЛЕ отката транзакции: та же сессия, свой commit."""
    db.rollback()
    log_action(db, **kwargs)
    db.commit()
