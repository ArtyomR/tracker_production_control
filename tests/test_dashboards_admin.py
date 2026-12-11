"""Дашборды, аудит, сброс демо (spec.md AC-15, AC-16, AC-20, FR-28..FR-33, FR-45)."""
from __future__ import annotations

from sqlalchemy import select

import app.db as app_db
from app.models import ProductionTask


def _prepare_demo_day(client, as_role):
    """Сценарий §13 шагов 1–3: закупка → выпуск → отгрузка 8 шт."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("PRODUCTION")
    r = client.post(
        "/api/v1/productions",
        json={"specification_id": 1, "qty": "10",
              "source_warehouse_id": 1, "target_warehouse_id": 3},
    )
    client.post(f"/api/v1/productions/{r.json()['id']}/post")
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "8", "price": "3500"}]},
    )
    client.post(f"/api/v1/shipments/{r.json()['id']}/post")


def test_ac15_purchaser_dashboard_below_min(client, as_role):
    """AC-15: ножки 30 при минимуме 40 → строка с дефицитом 10."""
    as_role("PURCHASER")
    r = client.get("/api/v1/dashboard/purchaser")
    assert r.status_code == 200
    below = {x["name"]: x for x in r.json()["below_min"]}
    assert "Ножка" in below
    assert below["Ножка"]["shortage"] == "10"
    assert below["Ножка"]["min_qty"] == "40"
    # столешницы (10 = минимум) и шурупы (100 = минимум) НЕ в списке
    assert "Столешница" not in below and "Шуруп" not in below


def test_purchaser_dashboard_after_purchase(client, as_role):
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    data = client.get("/api/v1/dashboard/purchaser").json()
    assert all(x["name"] != "Ножка" for x in data["below_min"])  # предупреждение исчезло
    assert len(data["recent_purchases"]) == 1
    assert data["recent_purchases"][0]["total_amount"] == "5000.00"
    assert data["top_suppliers"][0]["supplier_name"] == "ООО «Фурнитура»"
    assert data["top_suppliers"][0]["total"] == "5000.00"


def test_storekeeper_dashboard_tasks(client, as_role):
    """FR-29: черновики поступлений и отгрузок на дашборде кладовщика, без денег."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "5", "price": "200"}]},
    )
    receipt_id = r.json()["id"]
    as_role("STOREKEEPER")
    data = client.get("/api/v1/dashboard/storekeeper").json()
    assert [x["id"] for x in data["receipts_to_accept"]] == [receipt_id]
    assert data["shipments_to_confirm"] == []
    blob = str(data)
    for money in ("total_amount", "total_revenue", "price", "amount"):
        assert money not in blob  # §4.3: кладовщику без денежных полей отгрузок


def test_production_dashboard_no_money(client, as_role):
    """FR-30/BR-11: спецификации с индикатором и максимумом выпуска, без денег."""
    as_role("PRODUCTION")
    data = client.get("/api/v1/dashboard/production").json()
    assert data["specifications"][0]["product_name"] == "Стол офисный"
    assert data["specifications"][0]["max_producible"] == "7"
    assert data["specifications"][0]["available"] is True
    blob = str(data)
    for money in ("cost", "price", "amount", "revenue", "margin"):
        assert money not in blob
    assert data["kanban_counts"]["NEW"] == 2
    assert data["kanban_counts"]["READY"] == 1


def test_sales_dashboard(client, as_role):
    _prepare_demo_day(client, as_role)
    as_role("SALES")
    data = client.get("/api/v1/dashboard/sales").json()
    products = {p["name"]: p for p in data["product_stock"]}
    assert products["Стол офисный"]["qty"] == "2"
    assert "avg_cost" not in products["Стол офисный"]
    assert data["recent_shipments"][0]["total_revenue"] == "28000.00"
    blob = str(data)
    assert "total_cost" not in blob and "margin" not in blob


def test_ac16_director_dashboard(client, as_role):
    """AC-16: после шагов 1–3 — материалы 2200, ГП 4200, продажи 28000, маржа 40%."""
    _prepare_demo_day(client, as_role)
    as_role("DIRECTOR")
    data = client.get("/api/v1/dashboard/director").json()
    assert data["stock"]["materials"] == "2200.00"
    assert data["stock"]["finished"] == "4200.00"
    assert data["month_sales"] == "28000.00"
    assert data["month_cost"] == "16800.00"
    assert data["month_margin"] == "11200.00"
    assert data["margin_pct"] == "40.00"
    products = {p["name"]: p for p in data["top_products"]}
    assert products["Стол офисный"]["qty"] == "8"
    assert products["Стол офисный"]["revenue"] == "28000.00"
    customers = {c["name"]: c for c in data["top_customers"]}
    assert customers["ООО «Офис-Стиль»"]["revenue"] == "28000.00"


def test_dashboard_permissions(client, as_role):
    """FR-33: чужие дашборды недоступны."""
    as_role("SALES")
    assert client.get("/api/v1/dashboard/purchaser").status_code == 403
    assert client.get("/api/v1/dashboard/director").status_code == 403
    assert client.get("/api/v1/dashboard/sales").status_code == 200
    as_role("DIRECTOR")
    # §4.1: руководитель «просматривает все данные и дашборды»
    assert client.get("/api/v1/dashboard/sales").status_code == 200
    assert client.get("/api/v1/dashboard/director").status_code == 200


def test_ac20_audit_records(client, as_role):
    """AC-20/FR-43: аудит содержит создание, проведение и ошибки с пользователем."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    receipt_id = r.json()["id"]
    client.post(f"/api/v1/receipts/{receipt_id}/post")
    client.post(f"/api/v1/receipts/{receipt_id}/post")  # ошибка: повторное проведение
    as_role("ADMIN")
    data = client.get("/api/v1/audit").json()
    actions = {x["action"] for x in data["items"]}
    assert {"DOC_CREATE", "DOC_POST", "DOC_POST_FAILED", "LOGIN"} <= actions
    failed = next(x for x in data["items"] if x["action"] == "DOC_POST_FAILED")
    assert failed["user_login"] == "purchaser"
    assert failed["details"]["code"] == "DOC_STATUS"
    assert failed["created_at"]


def test_audit_director_no_details(client, as_role):
    """Руководителю — журнал без денежных details (матрица §4.2 «П»)."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("DIRECTOR")
    data = client.get("/api/v1/audit").json()
    assert data["items"], "руководитель видит журнал"
    posted = next(x for x in data["items"] if x["action"] == "DOC_POST")
    assert posted["details"] is None  # детали скрыты
    as_role("ADMIN")
    data = client.get("/api/v1/audit").json()
    posted = next(x for x in data["items"] if x["action"] == "DOC_POST")
    assert posted["details"] is not None


def test_ac_reset_demo(client, as_role):
    """FR-45/критерий 2.2.8: сброс возвращает исходное состояние за секунды."""
    _prepare_demo_day(client, as_role)
    as_role("ADMIN")
    r = client.post("/api/v1/demo/reset")
    assert r.status_code == 200
    with app_db.SessionLocal() as s:
        from app.models import Nomenclature, StockBalance, Warehouse

        leg = s.scalars(select(Nomenclature).where(Nomenclature.sku == "MAT-002")).one()
        wh = s.scalars(select(Warehouse).where(Warehouse.name == "Склад материалов")).one()
        b = s.get(StockBalance, (wh.id, leg.id))
        assert b.qty == 30 and b.avg_cost == 200
        tasks = s.scalars(select(ProductionTask)).all()
        assert {t.number: t.status for t in tasks} == {
            "T-0001": "NEW", "T-0002": "NEW", "T-0003": "READY",
        }
    # после сброса демонстрацию можно повторить: закупка снова работает
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    assert r.status_code == 201
    assert client.post(f"/api/v1/receipts/{r.json()['id']}/post").status_code == 200


def test_reset_admin_only(client, as_role):
    as_role("SALES")
    assert client.post("/api/v1/demo/reset").status_code == 403
    as_role("DIRECTOR")
    assert client.post("/api/v1/demo/reset").status_code == 403
