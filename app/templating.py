"""Jinja2-окружение: фильтры форматирования, меню по ролям, vendor-ассеты.

Форматы интерфейса (spec.md §1, §11.1): суммы — разделители тысяч + ₽,
количества — с единицей измерения, даты — ДД.ММ.ГГГГ.
"""
from __future__ import annotations

import secrets
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from . import db as _db
from .auth.permissions import caps_of
from .models import CompanySettings, User
from .types import (
    DOC_STATUS_RU,
    MOVEMENT_TYPE_RU,
    NOMENCLATURE_TYPE_RU,
    ROLE_RU,
    TASK_STATUS_RU,
    WAREHOUSE_TYPE_RU,
)

APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
TEMPLATES_DIR = PROJECT_DIR / "templates"
STATIC_DIR = PROJECT_DIR / "static"

CDN_URLS = {
    "bootstrap.min.css": "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css",
    "bootstrap.bundle.min.js": "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
    "htmx.min.js": "https://cdn.jsdelivr.net/npm/htmx.org@1.9.12/dist/htmx.min.js",
    "Sortable.min.js": "https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js",
}


def vendor(name: str) -> str:
    """Локальный файл ассета; если отсутствует — CDN-фоллбек."""
    if (STATIC_DIR / "vendor" / name).exists():
        return f"/static/vendor/{name}"
    return CDN_URLS.get(name, f"/static/vendor/{name}")


# --- Фильтры форматирования -------------------------------------------------

def money(value) -> str:
    """28000 → «28 000,00 ₽»."""
    if value is None:
        return "—"
    d = Decimal(value) if not isinstance(value, Decimal) else value
    s = f"{d:,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} ₽"


def money4(value) -> str:
    """Средняя себестоимость, 4 знака: 220.0000 → «220,0000 ₽»."""
    if value is None:
        return "—"
    d = Decimal(value) if not isinstance(value, Decimal) else value
    s = f"{d:,.4f}".replace(",", " ").replace(".", ",")
    return f"{s} ₽"


def qty(value, unit: str = "") -> str:
    """40.000 → «40 шт»; 2.500 → «2,5 шт»."""
    if value is None:
        return "—"
    d = Decimal(value) if not isinstance(value, Decimal) else value
    s = format(d.normalize(), "f").replace(".", ",")
    return f"{s} {unit}".strip()


def ddate(value) -> str:
    """ISO/дата → ДД.ММ.ГГГГ."""
    if value in (None, ""):
        return "—"
    if isinstance(value, str):
        value = date.fromisoformat(value)
    return value.strftime("%d.%m.%Y")


def dtm(value) -> str:
    if value in (None, ""):
        return "—"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.strftime("%d.%m.%Y %H:%M")


def num(value) -> str:
    """Число без единицы: 2.500 → «2,5»."""
    if value is None:
        return "—"
    d = Decimal(value) if not isinstance(value, Decimal) else value
    return format(d.normalize(), "f").replace(".", ",")


# --- Меню по ролям (spec.md §4.2, §11.1) ------------------------------------

MENU: dict[str, list[dict]] = {
    "ADMIN": [
        {"path": "/", "label": "Дашборд"},
        {"path": "/receipts", "label": "Поступления"},
        {"path": "/productions", "label": "Выпуски"},
        {"path": "/shipments", "label": "Отгрузки"},
        {"path": "/transfers", "label": "Перемещения"},
        {"path": "/adjustments", "label": "Инвентаризация"},
        {"path": "/kanban", "label": "Канбан"},
        {"path": "/specifications", "label": "Спецификации"},
        {"path": "/nomenclature", "label": "Номенклатура"},
        {"path": "/counterparties", "label": "Контрагенты"},
        {"path": "/warehouses", "label": "Склады"},
        {"path": "/stock", "label": "Остатки"},
        {"path": "/stock/movements", "label": "Движения"},
        {"path": "/stock-rules", "label": "Мин. остатки"},
        {"path": "/admin/users", "label": "Пользователи"},
        {"path": "/admin/audit", "label": "Аудит"},
    ],
    "PURCHASER": [
        {"path": "/", "label": "Дашборд"},
        {"path": "/receipts", "label": "Поступления"},
        {"path": "/nomenclature", "label": "Номенклатура"},
        {"path": "/counterparties", "label": "Контрагенты"},
        {"path": "/stock", "label": "Остатки"},
        {"path": "/stock-rules", "label": "Мин. остатки"},
    ],
    "STOREKEEPER": [
        {"path": "/", "label": "Дашборд"},
        {"path": "/stock", "label": "Остатки"},
        {"path": "/stock/movements", "label": "Движения"},
        {"path": "/receipts", "label": "Поступления"},
        {"path": "/shipments", "label": "Отгрузки"},
        {"path": "/transfers", "label": "Перемещения"},
        {"path": "/adjustments", "label": "Инвентаризация"},
        {"path": "/specifications", "label": "Спецификации"},
        {"path": "/productions", "label": "Выпуски"},
        {"path": "/nomenclature", "label": "Номенклатура"},
    ],
    "PRODUCTION": [
        {"path": "/", "label": "Дашборд"},
        {"path": "/kanban", "label": "Канбан"},
        {"path": "/specifications", "label": "Спецификации"},
        {"path": "/productions", "label": "Выпуски"},
        {"path": "/stock", "label": "Остатки"},
        {"path": "/nomenclature", "label": "Номенклатура"},
    ],
    "SALES": [
        {"path": "/", "label": "Дашборд"},
        {"path": "/shipments", "label": "Отгрузки"},
        {"path": "/kanban", "label": "Канбан"},
        {"path": "/stock", "label": "Остатки ГП"},
        {"path": "/counterparties", "label": "Контрагенты"},
        {"path": "/nomenclature", "label": "Номенклатура"},
    ],
    "DIRECTOR": [
        {"path": "/", "label": "Дашборд"},
        {"path": "/stock", "label": "Остатки"},
        {"path": "/stock/movements", "label": "Движения"},
        {"path": "/receipts", "label": "Поступления"},
        {"path": "/productions", "label": "Выпуски"},
        {"path": "/shipments", "label": "Отгрузки"},
        {"path": "/transfers", "label": "Перемещения"},
        {"path": "/adjustments", "label": "Инвентаризация"},
        {"path": "/specifications", "label": "Спецификации"},
        {"path": "/kanban", "label": "Канбан"},
        {"path": "/nomenclature", "label": "Номенклатура"},
        {"path": "/admin/audit", "label": "Аудит"},
    ],
}


def menu_items(role: str | None) -> list[dict]:
    if role is None:
        return []
    return MENU.get(role, [])


def _org_name(session) -> str:
    """Название организации; используется сессия ТЕКУЩЕГО запроса.

    Открывать вторую SessionLocal в рендер-пути нельзя: каждый запрос через
    get_db уже сидит в BEGIN IMMEDIATE (event-листенер в app/db.py), второе
    соединение в том же потоке конфликтовало бы по блокировке записи
    («database is locked»).
    """
    if session is None:
        return "ООО «Мебель-Про»"
    try:
        row = session.scalars(select(CompanySettings).limit(1)).first()
        return row.name if row and row.name else "ООО «Мебель-Про»"
    except Exception:
        return "ООО «Мебель-Про»"


def context_processor(request: Request) -> dict:
    """Глобальный контекст шаблонов: пользователь, роль, меню, CSRF, flash.

    Данные читаются через сессию запроса (request.state.db_session, которую
    завёл get_db). Если сессии нет (страницы без БД-зависимости, напр. /login
    до инициализации) — короткая собственная сессия, закрытая здесь же.
    """
    session = getattr(request.state, "db_session", None)
    own_session = False
    if session is None and _db.SessionLocal is not None:
        session = _db.SessionLocal()
        own_session = True
    try:
        user = None
        user_id = request.session.get("user_id")
        if user_id and session is not None:
            user = session.get(User, user_id)
            if user is not None and not user.is_active:
                user = None
        try:
            org = _org_name(session)
        except Exception:
            org = "ООО «Мебель-Про»"
    finally:
        if own_session:
            session.close()
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        request.session["csrf_token"] = token
    role = user.role if user else None
    return {
        "current_user": user,
        "role": role,
        "role_title": ROLE_RU.get(role, "") if role else "",
        "menu": menu_items(role),
        "capabilities": caps_of(role) if role else set(),
        "flash": request.session.pop("flash", None),
        "csrf_token": token,
        "org_name": org,
        "vendor": vendor,
    }


templates = Jinja2Templates(
    directory=str(TEMPLATES_DIR), context_processors=[context_processor]
)
templates.env.filters["money"] = money
templates.env.filters["money4"] = money4
templates.env.filters["qty"] = qty
templates.env.filters["num"] = num
templates.env.filters["ddate"] = ddate
templates.env.filters["dtm"] = dtm
# Те же функции доступны и как вызываемые глобальные: partials/_flash.html
# и страницы используют вызов num(...)/money(...) (двойная регистрация —
# фильтр |money остаётся каноничным способом в таблицах).
templates.env.globals["money"] = money
templates.env.globals["money4"] = money4
templates.env.globals["qty"] = qty
templates.env.globals["num"] = num
templates.env.globals["ddate"] = ddate
templates.env.globals["dtm"] = dtm
templates.env.globals["TASK_STATUS_RU"] = TASK_STATUS_RU
templates.env.globals["DOC_STATUS_RU"] = DOC_STATUS_RU
templates.env.globals["WAREHOUSE_TYPE_RU"] = WAREHOUSE_TYPE_RU
templates.env.globals["NOMENCLATURE_TYPE_RU"] = NOMENCLATURE_TYPE_RU
templates.env.globals["MOVEMENT_TYPE_RU"] = MOVEMENT_TYPE_RU
