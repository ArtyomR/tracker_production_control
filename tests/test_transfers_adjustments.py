"""Перемещение, инвентаризация, экспорт (spec.md AC-12, AC-21, AC-22, FR-25/26)."""
from __future__ import annotations

from sqlalchemy import select

import app.db as app_db
from app.warehouse.stock_engine import balances_match_movements


def test_ac21_transfer_preserves_total_value(client, as_role):
    """AC-21: 5 ножек материалы→цех: 5 и 5, суммарная стоимость 2200 ₽ не изменилась."""
    # подготовка §13 шаг 1: поступление ножек (средняя станет 220)
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("ADMIN")
    value_before = client.get("/api/v1/stock/value").json()

    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/transfers",
        json={"from_warehouse_id": 1, "to_warehouse_id": 2,
              "lines": [{"nomenclature_id": 2, "qty": "5"}]},
    )
    assert r.status_code == 201, r.text
    assert r.json()["number"].startswith("ПМ-")
    doc_id = r.json()["id"]
    assert client.post(f"/api/v1/transfers/{doc_id}/post").status_code == 200

    as_role("ADMIN")
    stock = client.get("/api/v1/stock").json()["items"]
    legs = [x for x in stock if x["sku"] == "MAT-002"]
    by_wh = {x["warehouse_type"]: x for x in legs}
    assert by_wh["MATERIALS"]["qty"] == "45"   # 50 − 5
    assert by_wh["WORKSHOP"]["qty"] == "5"
    value_after = client.get("/api/v1/stock/value").json()
    assert value_after["total"] == value_before["total"]
    # средняя перенеслась (по строке цеха)
    assert by_wh["WORKSHOP"]["avg_cost"] == "220.0000"
    with app_db.SessionLocal() as s:
        assert balances_match_movements(s) == []


def test_transfer_insufficient_409(client, as_role):
    """BR-01: перемещение большего количества отклоняется."""
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/transfers",
        json={"from_warehouse_id": 1, "to_warehouse_id": 2,
              "lines": [{"nomenclature_id": 2, "qty": "999"}]},
    )
    assert r.status_code == 201
    doc_id = r.json()["id"]
    r = client.post(f"/api/v1/transfers/{doc_id}/post")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "INSUFFICIENT_STOCK"
    # документ остался черновиком
    assert client.get(f"/api/v1/transfers/{doc_id}").json()["status"] == "DRAFT"


def test_sales_purchaser_no_transfer_access(client, as_role):
    """Матрица §4.2: перемещения — только кладовщик/админ."""
    as_role("SALES")
    assert client.get("/api/v1/transfers").status_code == 403
    as_role("PURCHASER")
    assert client.get("/api/v1/transfers").status_code == 403
    as_role("DIRECTOR")
    assert client.get("/api/v1/transfers").status_code == 200  # П


def test_ac22_adjustment_writeoff_workshop(client, as_role):
    """AC-22: инвентаризация в цехе 5→4: списание 1 ножки по 220 ₽."""
    # ножки в цех: поступление 20 (средняя 220) и перемещение 5 шт
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("STOREKEEPER")
    t = client.post(
        "/api/v1/transfers",
        json={"from_warehouse_id": 1, "to_warehouse_id": 2,
              "lines": [{"nomenclature_id": 2, "qty": "5"}]},
    ).json()["id"]
    client.post(f"/api/v1/transfers/{t}/post")

    # инвентаризация в цехе: учет 5, факт 4
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 2, "lines": [{"nomenclature_id": 2, "fact_qty": "4"}]},
    )
    assert r.status_code == 201, r.text
    assert r.json()["number"].startswith("ИН-")
    doc_id = r.json()["id"]
    line = r.json()["lines"][0]
    assert line["book_qty"] == "5" and line["fact_qty"] == "4" and line["diff_qty"] == "-1"

    as_role("ADMIN")
    # до списания: материалы 23200 − 1100 (5 ножек ушли в цех) = 22100
    assert client.get("/api/v1/stock/value").json()["materials"] == "22100.00"
    as_role("STOREKEEPER")
    r = client.post(f"/api/v1/adjustments/{doc_id}/post")
    assert r.status_code == 200, r.text
    assert r.json()["lines"][0]["unit_cost"] == "220.0000"
    assert r.json()["lines"][0]["amount"] == "220.00"

    as_role("ADMIN")
    data = client.get("/api/v1/dashboard/director").json()
    assert data["stock"]["materials"] == "22100.00"
    assert data["stock"]["workshop"] == "880.00"     # 4 × 220
    stock = client.get("/api/v1/stock", params={"warehouse_id": 2}).json()["items"]
    assert stock[0]["qty"] == "4"
    with app_db.SessionLocal() as s:
        assert balances_match_movements(s) == []


def test_negative_fact_rejected(client, as_role):
    """BR-24/сценарий §13 шаг 7: отрицательный факт отклоняется."""
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 2, "lines": [{"nomenclature_id": 2, "fact_qty": "-3"}]},
    )
    assert r.status_code == 422  # pattern не пропускает минус
    assert client.get("/api/v1/adjustments").json()["items"] == []


def test_adjustment_surplus_by_avg(client, as_role):
    """Дооприходование излишка по средней (FR-26)."""
    as_role("STOREKEEPER")
    # цех пуст; факт 2 ножки → дооприходование 2 шт
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 2, "lines": [{"nomenclature_id": 2, "fact_qty": "2"}]},
    )
    doc_id = r.json()["id"]
    r = client.post(f"/api/v1/adjustments/{doc_id}/post")
    assert r.status_code == 422  # средней нет (остаток 0, средняя 0), цена не введена
    assert r.json()["error"]["code"] == "REQUIRED_FIELD"
    assert "цену оприходования" in r.json()["error"]["message"]

    # укажем цену 200 — по средней материалов
    as_role("ADMIN")
    client.post(f"/api/v1/adjustments/{doc_id}/cancel")
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 2,
              "lines": [{"nomenclature_id": 2, "fact_qty": "2", "unit_cost": "200"}]},
    )
    doc_id = r.json()["id"]
    r = client.post(f"/api/v1/adjustments/{doc_id}/post")
    assert r.status_code == 200, r.text
    assert r.json()["lines"][0]["unit_cost"] == "200.0000"
    as_role("ADMIN")
    stock = client.get("/api/v1/stock", params={"warehouse_id": 2}).json()["items"]
    assert stock[0]["qty"] == "2"
    assert stock[0]["avg_cost"] == "200.0000"


def test_surplus_by_existing_avg(client, as_role):
    """Дооприходование по текущей средней, если она есть."""
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 1, "lines": [{"nomenclature_id": 2, "fact_qty": "31"}]},  # было 30
    )
    doc_id = r.json()["id"]
    r = client.post(f"/api/v1/adjustments/{doc_id}/post")
    assert r.status_code == 200, r.text
    assert r.json()["lines"][0]["diff_qty"] == "1"
    assert r.json()["lines"][0]["unit_cost"] == "200.0000"  # текущая средняя


def test_adjustment_unpost(client, as_role):
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 1, "lines": [{"nomenclature_id": 2, "fact_qty": "31"}]},
    )
    doc_id = r.json()["id"]
    client.post(f"/api/v1/adjustments/{doc_id}/post")
    as_role("ADMIN")
    r = client.post(f"/api/v1/adjustments/{doc_id}/unpost")
    assert r.status_code == 200
    stock = client.get("/api/v1/stock", params={"q": "Ножка"}).json()["items"]
    assert stock[0]["qty"] == "30"
    with app_db.SessionLocal() as s:
        assert balances_match_movements(s) == []


def test_export_stock_csv(client, as_role):
    """Should: экспорт остатков в CSV (админ/руководитель)."""
    as_role("ADMIN")
    r = client.get("/api/v1/export/stock.csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    text = r.content.decode("utf-8-sig")
    lines = text.strip().split("\n")
    assert lines[0].startswith("Склад;Артикул;Наименование")
    assert any("MAT-002;Ножка" in line for line in lines)
    assert any("220.0000" in line for line in lines) is False  # до поступления 200
    assert any(";200.0000;" in line for line in lines)
    as_role("SALES")
    assert client.get("/api/v1/export/stock.csv").status_code == 403
    as_role("DIRECTOR")
    assert client.get("/api/v1/export/stock.csv").status_code == 200
