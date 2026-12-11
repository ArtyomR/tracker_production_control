"""Сервис аутентификации: выбор роли (используется API и страницей входа)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..errors import validation
from ..models import User
from ..types import Role


def switch_role(db: Session, role: str) -> User:
    """Демо-вход выбором роли без пароля (D-07, A-20)."""
    if role not in {r.value for r in Role}:
        raise validation("Неизвестная роль.")
    user = db.scalars(
        select(User).where(User.role == role, User.is_active == True)  # noqa: E712
    ).first()
    if user is None:
        raise validation("Для этой роли нет активного пользователя.")
    log_action(
        db,
        user_id=user.id,
        action="LOGIN",
        entity_type="user",
        entity_id=user.id,
        details={"role": role},
    )
    return user
