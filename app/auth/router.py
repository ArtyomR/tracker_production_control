"""/auth/*: демо-вход выбором роли без пароля (spec.md D-07, §10.1, §12.6)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..db import get_db
from ..errors import validation
from ..models import User
from ..types import Role, ROLE_RU
from .deps import get_current_user
from .permissions import caps_of
from .service import switch_role

router = APIRouter(prefix="/auth", tags=["auth"])


class RoleSwitch(BaseModel):
    role: str


@router.get("/roles")
def auth_roles(db: Session = Depends(get_db)) -> dict:
    """Список ролей и демо-пользователей для переключателя входа."""
    users = db.scalars(select(User).where(User.is_active == True)).all()  # noqa: E712
    by_role: dict[str, list[dict]] = {}
    for u in users:
        by_role.setdefault(u.role, []).append({"login": u.login, "full_name": u.full_name})
    roles = [
        {"role": role.value, "title": ROLE_RU[role.value], "users": by_role.get(role.value, [])}
        for role in Role
    ]
    return {"roles": roles}


@router.post("/switch")
def auth_switch(
    payload: RoleSwitch, request: Request, db: Session = Depends(get_db)
) -> dict:
    user = switch_role(db, payload.role)
    request.session["user_id"] = user.id
    return {"login": user.login, "full_name": user.full_name, "role": user.role}


@router.post("/logout")
def auth_logout(
    request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict:
    log_action(db, user_id=user.id, action="LOGOUT", entity_type="user", entity_id=user.id)
    request.session.clear()
    return {"ok": True}


@router.get("/me")
def auth_me(user: User = Depends(get_current_user)) -> dict:
    return {
        "login": user.login,
        "full_name": user.full_name,
        "role": user.role,
        "role_title": ROLE_RU.get(user.role, user.role),
        "capabilities": sorted(caps_of(user.role)),
    }
