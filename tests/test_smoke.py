"""Smoke-тесты каркаса (Этап 1): /healthz, вход по ролям, seed §12, инвариант остатков."""
from __future__ import annotations

from sqlalchemy import select

import app.db as app_db
from app.models import Nomenclature, StockBalance, Warehouse
from app.warehouse.stock_engine import balances_match_movements

ALL_ROLES = {"ADMIN", "PURCHASER", "STOREKEEPER", "PRODUCTION", "SALES", "DIRECTOR"}


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_roles_list(client):
    r = client.get("/api/v1/auth/roles")
    assert r.status_code == 200
    roles = {x["role"] for x in r.json()["roles"]}
    assert roles == ALL_ROLES
    sales = next(x for x in r.json()["roles"] if x["role"] == "SALES")
    assert sales["users"][0]["login"] == "sales"


def test_switch_and_me(client, as_role):
    r = as_role("SALES")
    assert r.json()["role"] == "SALES"
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["login"] == "sales"
    assert me.json()["role_title"] == "Продажник"
    assert "shipments.manage" in me.json()["capabilities"]
    assert "receipts.manage" not in me.json()["capabilities"]


def test_me_unauthorized(client):
    r = client.get("/api/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "NOT_AUTHENTICATED"


def test_switch_invalid_role(client):
    r = client.post("/api/v1/auth/switch", json={"role": "HACKER"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_logout(client, as_role):
    as_role("ADMIN")
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_login_page_renders(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert "Продажник" in r.text
    assert "Демо" in r.text or "демо" in r.text


def test_login_page_submit(client):
    page = client.get("/login")
    assert page.status_code == 200
    # CSRF-токен устанавливается при рендере; извлечь из формы
    import re

    m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert m, "csrf_token отсутствует в форме входа"
    r = client.post(
        "/login",
        data={"csrf_token": m.group(1), "role": "PRODUCTION"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    me = client.get("/api/v1/auth/me")
    assert me.json()["role"] == "PRODUCTION"


def test_seed_balances_match_spec(client):
    """Стартовые остатки §12.4: 10×1200 + 30×200 + 100×2 = 18 200 ₽."""
    with app_db.SessionLocal() as s:
        leg = s.scalars(select(Nomenclature).where(Nomenclature.sku == "MAT-002")).one()
        table = s.scalars(select(Nomenclature).where(Nomenclature.sku == "PRD-001")).one()
        wh_mat = s.scalars(select(Warehouse).where(Warehouse.name == "Склад материалов")).one()
        wh_fin = s.scalars(select(Warehouse).where(Warehouse.name == "Склад готовой продукции")).one()

        b_leg = s.get(StockBalance, (wh_mat.id, leg.id))
        assert b_leg is not None
        assert b_leg.qty == 30
        assert b_leg.avg_cost == 200

        b_table = s.get(StockBalance, (wh_fin.id, table.id))
        assert b_table is not None
        assert b_table.qty == 0
        assert b_table.avg_cost == 0

        total = sum(
            b.qty * b.avg_cost for b in s.scalars(select(StockBalance)).all()
        )
        assert total == 18200


def test_balances_equal_movements_sum(client):
    """Инвариант §9.3: остаток = сумма движений по каждой паре."""
    with app_db.SessionLocal() as s:
        assert balances_match_movements(s) == []


def test_seed_tasks(client):
    with app_db.SessionLocal() as s:
        from app.models import ProductionTask

        numbers = {t.number: t.status for t in s.scalars(select(ProductionTask)).all()}
        assert numbers == {
            "T-0001": "NEW",
            "T-0002": "NEW",
            "T-0003": "READY",
        }


def test_dashboard_requires_auth(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
