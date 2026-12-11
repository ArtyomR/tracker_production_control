"""HTML-страницы: вход, каркас, дашборд роли (spec.md §6.6, FR-28..FR-33).

Дашборд формируется данными analytics.dashboard с учетом роли; раздел
руководителя (FR-32) видят также администратор (§4.1). Данные читаются
через сессию запроса (get_db) — новых сессий в рендер-путях нет.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..analytics import dashboard as analytics_dashboard
from ..audit import log_action
from ..auth.deps import csrf_check, get_current_user
from ..auth.permissions import caps_of
from ..auth.service import switch_role
from ..db import get_db
from ..models import User
from ..templating import templates
from ..types import ROLE_RU, Role

router = APIRouter()


def set_flash(request: Request, kind: str, message: str, details=None) -> None:
    """Flash-сообщение в сессии: kind — вариант Bootstrap (success/danger/warning)."""
    request.session["flash"] = {"kind": kind, "message": message, "details": details}


@router.get("/login")
def login_page(request: Request, db: Session = Depends(get_db)):
    users = db.scalars(select(User).where(User.is_active == True)).all()  # noqa: E712
    by_role: dict[str, list[User]] = {}
    for u in users:
        by_role.setdefault(u.role, []).append(u)
    roles = [
        {"role": r.value, "title": ROLE_RU[r.value], "users": by_role.get(r.value, [])}
        for r in Role
    ]
    return templates.TemplateResponse(request, "login.html", {"roles": roles})


@router.post("/login")
async def login_submit(request: Request, db: Session = Depends(get_db)):
    await csrf_check(request)
    form = await request.form()
    user = switch_role(db, str(form.get("role", "")))
    request.session["user_id"] = user.id
    set_flash(request, "success", f"Роль выбрана: {ROLE_RU.get(user.role, user.role)}.")
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
async def logout(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await csrf_check(request)
    log_action(db, user_id=user.id, action="LOGOUT", entity_type="user", entity_id=user.id)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@router.get("/")
def dashboard(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Дашборд роли (FR-28..FR-32): данные — из analytics.dashboard; раздел
    руководителя (включая селектор месяца ?month=YYYY-MM) видят DIRECTOR
    и ADMIN (§4.1), раздел закупщика не изменяется."""
    ctx: dict = {}
    caps = caps_of(user.role)
    if user.role == Role.PURCHASER.value:
        ctx = analytics_dashboard.dashboard_purchaser(db, user=user)
    elif user.role == Role.STOREKEEPER.value:
        ctx = analytics_dashboard.dashboard_storekeeper(db, user=user)
    elif user.role == Role.PRODUCTION.value:
        ctx = analytics_dashboard.dashboard_production(db, user=user)
    elif user.role == Role.SALES.value:
        ctx = analytics_dashboard.dashboard_sales(db, user=user)
    elif "dashboard.director" in caps:  # DIRECTOR + ADMIN (§4.1)
        ctx = analytics_dashboard.dashboard_director(
            db, user=user, month=request.query_params.get("month")
        )
        ctx["can_export_stock"] = "stock.export" in caps
        ctx["can_reset_demo"] = "demo.reset" in caps
        ctx["is_admin"] = user.role == Role.ADMIN.value
    return templates.TemplateResponse(request, "dashboard.html", ctx)
