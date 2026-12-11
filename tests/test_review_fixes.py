"""Регрессионные тесты по финальному код-ревью (этапы 2–6)."""
from __future__ import annotations

import re


def _csrf(page_html: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', page_html)
    assert m, "csrf_token не найден"
    return m.group(1)


def test_review1_print_receipt_for_purchaser_and_storekeeper(client, as_role):
    """CRITICAL#1: печать поступления у закупщика/кладовщика — 200, с ценами (§4.3)."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    receipt_id = r.json()["id"]
    client.post(f"/api/v1/receipts/{receipt_id}/post")
    for role in ("PURCHASER", "STOREKEEPER"):
        as_role(role)
        card = client.get(f"/api/v1/receipts/{receipt_id}").json()
        assert card["lines"][0]["price"] == "250.00", role
        page = client.get(f"/print/receipt/{receipt_id}?form=order")
        assert page.status_code == 200, role
        assert "250,00 ₽" in page.text
        assert "5 000,00 ₽" in page.text
        assert client.get(f"/print/receipt/{receipt_id}?form=invoice").status_code == 200


def test_review2_adjustment_draft_save_page(client, as_role):
    """MAJOR#2: черновик инвентаризации можно исправить через страницу (без 404)."""
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/adjustments",
        json={"warehouse_id": 2, "lines": [{"nomenclature_id": 2, "fact_qty": "5"}]},
    )
    doc_id = r.json()["id"]
    version = r.json()["version"]
    page = client.get(f"/adjustments/{doc_id}")
    token = _csrf(page.text)
    r2 = client.post(
        f"/adjustments/{doc_id}/save",
        data={
            "csrf_token": token, "doc_date": "2026-12-09", "warehouse_id": "2",
            "comment": "уточнено", "version": str(version),
            "nomenclature_id": "2", "fact_qty": "4", "unit_cost": "",
        },
        follow_redirects=False,
    )
    assert r2.status_code == 303, r2.text
    doc = client.get(f"/api/v1/adjustments/{doc_id}").json()
    assert doc["lines"][0]["fact_qty"] == "4"
    assert doc["comment"] == "уточнено"


def test_review3_shipment_prefill_from_kanban(client, as_role):
    """MAJOR#3: из карточки канбана отгрузка создается с task_id (FR-36)."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("PRODUCTION")
    client.post("/api/v1/tasks/1/transition", json={"to": "READY"})
    client.post("/api/v1/tasks/1/transition", json={"to": "IN_WORK"})
    client.post("/api/v1/tasks/1/transition", json={"to": "RELEASED"})
    as_role("SALES")
    board_html = client.get("/kanban").text
    assert "/shipments/new?task_id=1" in board_html
    new_page = client.get(
        "/shipments/new", params={"task_id": 1, "product_id": 4, "qty": "10"}
    )
    assert 'name="task_id" value="1"' in new_page.text
    assert 'value="10"' in new_page.text
    token = _csrf(new_page.text)
    r = client.post(
        "/shipments/new/save",
        data={
            "csrf_token": token, "doc_date": "2026-12-09", "customer_id": "3",
            "warehouse_id": "3", "task_id": "1",
            "product_id": "4", "qty": "10", "price": "3500",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    doc_id = r.headers["location"].rstrip("/").split("/")[-1]
    card_page = client.get(f"/shipments/{doc_id}")
    token = _csrf(card_page.text)
    r = client.post(f"/shipments/{doc_id}/post-page", data={"csrf_token": token},
                    follow_redirects=False)
    assert r.status_code == 303
    as_role("PRODUCTION")
    task = client.get("/api/v1/tasks/1").json()
    assert task["status"] == "SHIPPED"


def test_review4_kanban_js_network_banner(client, as_role):
    """MAJOR#4: kanban.js содержит обработчик сетевой ошибки с баннером."""
    js = open("static/js/kanban.js", encoding="utf-8").read()
    assert "Сервер недоступен" in js


def test_review8_transfer_warehouse_type_rules(client, as_role):
    """MINOR#8: BR-17 для перемещений: ГП только между FINISHED, материалы
    только между MATERIALS/WORKSHOP. Проверяется на создании черновика."""
    as_role("STOREKEEPER")
    # id 4 = «Стол офисный» (PRODUCT): материалы → цех запрещены
    r = client.post(
        "/api/v1/transfers",
        json={"from_warehouse_id": 1, "to_warehouse_id": 2,
              "lines": [{"nomenclature_id": 4, "qty": "1"}]},
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "WAREHOUSE_TYPE"
    # id 2 = «Ножка» (MATERIAL): на склад ГП запрещено
    r = client.post(
        "/api/v1/transfers",
        json={"from_warehouse_id": 1, "to_warehouse_id": 3,
              "lines": [{"nomenclature_id": 2, "qty": "1"}]},
    )
    assert r.status_code == 422
    # валидный вариант
    r = client.post(
        "/api/v1/transfers",
        json={"from_warehouse_id": 1, "to_warehouse_id": 2,
              "lines": [{"nomenclature_id": 2, "qty": "1"}]},
    )
    assert r.status_code == 201


def test_review7_unpost_production_with_shipped_task(client, as_role):
    """MINOR#7: нельзя отменить выпуск, если по заданию проведена отгрузка."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("PRODUCTION")
    client.post("/api/v1/tasks/1/transition", json={"to": "READY"})
    r = client.post("/api/v1/tasks/1/transition", json={"to": "IN_WORK"}).json()
    prod_id = r["production_id"]
    client.post("/api/v1/tasks/1/transition", json={"to": "RELEASED"})
    as_role("SALES")
    r = client.post("/api/v1/shipments", json={"customer_id": 3, "warehouse_id": 3,
        "task_id": 1, "lines": [{"product_id": 4, "qty": "10", "price": "3500"}]})
    client.post(f"/api/v1/shipments/{r.json()['id']}/post")
    as_role("ADMIN")
    r = client.post(f"/api/v1/productions/{prod_id}/unpost")
    assert r.status_code == 409
    assert "отгрузка" in r.json()["error"]["message"]


def test_review6_cancel_task_in_work(client, as_role):
    """MINOR#6: задание «В работе» отменяется вместе с черновиком выпуска."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("PRODUCTION")
    client.post("/api/v1/tasks/1/transition", json={"to": "READY"})
    r = client.post("/api/v1/tasks/1/transition", json={"to": "IN_WORK"}).json()
    assert r["status"] == "IN_WORK"
    draft_prod = r["production_id"]
    r = client.post("/api/v1/tasks/1/transition", json={"to": "CANCELLED"})
    assert r.status_code == 200, r.text
    prod = client.get(f"/api/v1/productions/{draft_prod}").json()
    assert prod["status"] == "CANCELLED"
    task = client.get("/api/v1/tasks/1").json()
    assert task["status"] == "CANCELLED"
