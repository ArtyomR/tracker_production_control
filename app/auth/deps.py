"""Зависимости FastAPI: текущий пользователь, проверка прав, CSRF форм.

Право «чтение справочника для выбора» ≠ «редактирование»: справочники
с расширением .view доступны для подстановки в формы, .manage — на изменение.
"""
from __future__ import annotations

import secrets
from typing import Callable

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from ..db import get_db
from ..errors import forbidden, not_authenticated
from ..models import User
from .permissions import caps_of


def get_current_user(
    request: Request, db: Session = Depends(get_db)
) -> User:
    user_id = request.session.get("user_id")
    if not user_id:
        raise not_authenticated()
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise not_authenticated()
    return user


def require(*needed: str) -> Callable[[User], User]:
    """Разрешить запрос, только если у роли есть ВСЕ перечисленные capability (BR-08)."""

    def dep(user: User = Depends(get_current_user)) -> User:
        have = caps_of(user.role)
        if not set(needed) <= have:
            raise forbidden()
        return user

    return dep


def require_any(*needed: str) -> Callable[[User], User]:
    def dep(user: User = Depends(get_current_user)) -> User:
        have = caps_of(user.role)
        if not have & set(needed):
            raise forbidden()
        return user

    return dep


async def csrf_check(request: Request) -> None:
    """CSRF для HTML-форм (§15): скрытое поле csrf_token против сессии.

    JSON API не требует CSRF-токена: cookie SameSite=Lax не отправляется
    на кросс-сайтовые запросы, CORS закрыт по умолчанию.
    """
    form = await request.form()
    token = form.get("csrf_token")
    session_token = request.session.get("csrf_token")
    if (
        not session_token
        or not token
        or not secrets.compare_digest(str(token), str(session_token))
    ):
        raise forbidden()


def ensure_csrf_session(request: Request) -> str:
    """Гарантирует наличие токена в сессии и возвращает его (для рендера форм)."""
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        request.session["csrf_token"] = token
    return token
