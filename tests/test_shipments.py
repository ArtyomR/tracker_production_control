"""Отгрузки и фильтрация полей (spec.md AC-06, AC-07, AC-08, FR-36 частичная отгрузка)."""
from __future__ import annotations

import pytest


def _produce_10_tables(client, as_role):
    """Подготовка §13: поступление 20 ножек → выпуск 10 столов."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={
            "supplier_id": 2,
            "warehouse_id": 1,
            "lines": [{"material_id": 2, "qty": "20", "price": "250"}],
        },
    )
    receipt_id = r.json()["id"]
    client.post(f"/api/v1/receipts/{receipt_id}/post")
    as_role("PRODUCTION")
    r = client.post(
        "/api/v1/productions",
        json={"specification_id": 1, "qty": "10",
              "source_warehouse_id": 1, "target_warehouse_id": 3},
    )
    prod_id = r.json()["id"]
    assert client.post(f"/api/v1/productions/{prod_id}/post").status_code == 200
    return prod_id


def _create_shipment(client, qty="12", price="3500", customer=3, warehouse=3, task_id=None):
    return client.post(
        "/api/v1/shipments",
        json={
            "customer_id": customer,
            "warehouse_id": warehouse,
            "lines": [{"product_id": 4, "qty": qty, "price": price}],
            "task_id": task_id,
        },
    )


def _receive_and_release_task_1(client, as_role):
    """Поступление 20 ножек → задание T-0001 через канбан до «Выпущено» (ГП 10)."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={
            "supplier_id": 2,
            "warehouse_id": 1,
            "lines": [{"material_id": 2, "qty": "20", "price": "250"}],
        },
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("PRODUCTION")
    assert client.post("/api/v1/tasks/1/transition", json={"to": "READY"}).status_code == 200
    assert client.post("/api/v1/tasks/1/transition", json={"to": "IN_WORK"}).status_code == 200
    r = client.post("/api/v1/tasks/1/transition", json={"to": "RELEASED"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RELEASED"


def _release_tasks_1_and_3(client, as_role):
    """Сырье на 15 столов (T-0001 — 10 шт, T-0003 — 5 шт), оба задания — «Выпущено»."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={
            "supplier_id": 2,
            "warehouse_id": 1,
            "lines": [
                {"material_id": 1, "qty": "5", "price": "1200"},  # столешницы 10 → 15
                {"material_id": 2, "qty": "30", "price": "200"},  # ножки 30 → 60
                {"material_id": 3, "qty": "50", "price": "2"},  # шурупы 100 → 150
            ],
        },
    )
    assert r.status_code == 201, r.text
    assert client.post(f"/api/v1/receipts/{r.json()['id']}/post").status_code == 200

    as_role("PRODUCTION")
    for task_id, steps in ((1, ("READY", "IN_WORK", "RELEASED")), (3, ("IN_WORK", "RELEASED"))):
        for to in steps:
            r = client.post(f"/api/v1/tasks/{task_id}/transition", json={"to": to})
            assert r.status_code == 200, r.text


def _task(client, task_id=1):
    return client.get(f"/api/v1/tasks/{task_id}").json()


def test_ac06_shipment_more_than_stock_409(client, as_role):
    """AC-06: отгрузка 12 столов при остатке 10 → 409, остатки не меняются."""
    _produce_10_tables(client, as_role)
    as_role("SALES")
    r = _create_shipment(client, qty="12")
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    assert r.json()["status"] == "DRAFT"

    r = client.post(f"/api/v1/shipments/{doc_id}/post")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "INSUFFICIENT_STOCK"
    assert "Остаток: 10 шт" in err["message"]
    assert "требуется: 12 шт" in err["message"]
    assert err["details"][0]["nomenclature"] == "Стол офисный"

    # остатки не изменились; документ остался черновиком
    doc = client.get(f"/api/v1/shipments/{doc_id}").json()
    assert doc["status"] == "DRAFT"
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Стол офисный"]["qty"] == "10"


def test_ac07_shipment_full_cycle(client, as_role):
    """AC-07: 8×3500 → выручка 28000, себестоимость 16800, маржа 11200 (40%)."""
    _produce_10_tables(client, as_role)
    as_role("SALES")
    doc_id = _create_shipment(client, qty="8").json()["id"]
    r = client.post(f"/api/v1/shipments/{doc_id}/post")
    assert r.status_code == 200, r.text

    # продажник видит выручку, но НЕ видит себестоимость и маржу (BR-09/AC-08)
    doc = r.json()
    assert doc["total_revenue"] == "28000.00"
    for key in ("total_cost", "margin", "margin_pct", "unit_cost", "cost_amount"):
        assert key not in doc
    assert doc["lines"][0]["price"] == "3500.00"
    assert "unit_cost" not in doc["lines"][0]

    as_role("DIRECTOR")
    doc = client.get(f"/api/v1/shipments/{doc_id}").json()
    assert doc["total_cost"] == "16800.00"
    assert doc["margin"] == "11200.00"
    assert doc["margin_pct"] == "40.00"
    assert doc["lines"][0]["unit_cost"] == "2100.0000"

    as_role("ADMIN")
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Стол офисный"]["qty"] == "2"
    assert stock["Стол офисный"]["avg_cost"] == "2100.0000"


def test_storekeeper_sees_no_money_in_shipment(client, as_role):
    """§4.3: кладовщик видит количества, но не цены продажи/выручку."""
    _produce_10_tables(client, as_role)
    as_role("SALES")
    doc_id = _create_shipment(client, qty="8").json()["id"]
    client.post(f"/api/v1/shipments/{doc_id}/post")
    as_role("STOREKEEPER")
    doc = client.get(f"/api/v1/shipments/{doc_id}").json()
    for key in ("price", "amount", "total_revenue", "total_cost", "margin", "margin_pct",
                "unit_cost", "cost_amount"):
        assert key not in doc, key
    assert doc["lines"][0]["qty"] == "8"  # количества видны (подтверждение отгрузки)


def test_shipment_validation(client, as_role):
    """BR-03/04/17: без покупателя, нулевая цена, не тот склад."""
    _produce_10_tables(client, as_role)
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"warehouse_id": 3, "lines": [{"product_id": 4, "qty": "1", "price": "100"}]},
    )
    assert r.status_code == 422
    assert r.json()["error"]["message"] == "Укажите покупателя."

    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "1", "price": "0"}]},
    )
    assert r.status_code == 422
    assert "больше нуля" in r.json()["error"]["message"]

    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 1,
              "lines": [{"product_id": 4, "qty": "1", "price": "100"}]},
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "WAREHOUSE_TYPE"


def test_production_role_blocked_from_shipments(client, as_role):
    """BR-08: производственнику отгрузки недоступны (матрица «—»)."""
    as_role("PRODUCTION")
    assert client.get("/api/v1/shipments").status_code == 403
    r = _create_shipment(client, qty="1")
    assert r.status_code == 403


def test_sales_cannot_ship_from_materials_warehouse(client, as_role):
    as_role("SALES")
    r = _create_shipment(client, warehouse=1, qty="1")
    assert r.status_code == 422


def test_partial_shipment_kanban(client, as_role):
    """FR-36: частичная отгрузка не переводит задание в «Отгружено»."""
    as_role("PRODUCTION")
    _receive_and_release_task_1(client, as_role)

    as_role("SALES")
    # отгрузка 8 из 10 с привязкой к заданию
    doc_id = _create_shipment(client, qty="8", task_id=1).json()["id"]
    assert client.post(f"/api/v1/shipments/{doc_id}/post").status_code == 200

    as_role("PRODUCTION")
    task = client.get("/api/v1/tasks/1").json()
    assert task["status"] == "RELEASED"  # осталась в «Выпущено»
    assert task["shipped_qty"] == "8"
    assert task["shipped_full"] is False

    # попытка перевести в «Отгружено» (право у продажника) → 409 о частичной отгрузке
    as_role("SALES")
    r = client.post("/api/v1/tasks/1/transition", json={"to": "SHIPPED"})
    assert r.status_code == 409
    assert "8" in r.json()["error"]["message"] and "10" in r.json()["error"]["message"]

    # досылаем 2 шт → задание становится SHIPPED автоматически
    as_role("SALES")
    doc2 = _create_shipment(client, qty="2", task_id=1).json()
    assert client.post(f"/api/v1/shipments/{doc2['id']}/post").status_code == 200
    as_role("PRODUCTION")
    task = client.get("/api/v1/tasks/1").json()
    assert task["status"] == "SHIPPED"
    assert task["shipped_qty"] == "10"


def test_unlinked_shipment_counts_toward_released_task(client, as_role):
    """FR-36 для отгрузки из раздела продаж (без task_id, §13 шаг 3): карточка
    показывает «отгружено 8 из 10», полная отгрузка переводит задание в
    «Отгружено», отмена проведения возвращает в «Выпущено»."""
    as_role("PRODUCTION")
    _receive_and_release_task_1(client, as_role)

    as_role("SALES")
    doc_id = _create_shipment(client, qty="8").json()["id"]  # как «Быстрая отгрузка»
    assert client.post(f"/api/v1/shipments/{doc_id}/post").status_code == 200

    task = _task(client)
    assert task["status"] == "RELEASED"  # осталась в «Выпущено»
    assert task["shipped_qty"] == "8"
    assert task["shipped_full"] is False
    assert task["qty_to_ship"] == "2"
    # выпуск проведён — сырьё уже списано, дефицита на карточке нет
    assert task["available"] is None
    assert task["shortage_summary"] is None

    # попытка перевести в «Отгружено» → 409 о частичной отгрузке
    r = client.post("/api/v1/tasks/1/transition", json={"to": "SHIPPED"})
    assert r.status_code == 409
    assert "отгружено 8 из 10" in r.json()["error"]["message"]

    # остаток 2 шт — тоже из раздела продаж → задание полностью отгружено
    doc2 = _create_shipment(client, qty="2").json()
    assert client.post(f"/api/v1/shipments/{doc2['id']}/post").status_code == 200
    assert _task(client)["status"] == "SHIPPED"

    # отмена проведения отгрузки 8 шт (§13 шаг 6): задание снова «Выпущено»
    as_role("ADMIN")
    assert client.post(f"/api/v1/shipments/{doc_id}/unpost").status_code == 200
    task = _task(client)
    assert task["status"] == "RELEASED"
    assert task["shipped_qty"] == "2"


def test_unlinked_shipments_distributed_by_due_date(client, as_role):
    """Два выпущенных задания на один продукт: отгрузки без привязки закрывают
    раннее задание первым (T-0001 — 15.12, T-0003 — 17.12) и не считаются дважды."""
    _release_tasks_1_and_3(client, as_role)

    as_role("SALES")
    first = _create_shipment(client, qty="8").json()["id"]
    assert client.post(f"/api/v1/shipments/{first}/post").status_code == 200
    assert _task(client, 1)["shipped_qty"] == "8"
    assert _task(client, 3)["shipped_qty"] == "0"
    assert _task(client, 3)["status"] == "RELEASED"

    # ещё 7 шт: 2 достаются T-0001, остальные 5 — T-0003
    second = _create_shipment(client, qty="7").json()["id"]
    assert client.post(f"/api/v1/shipments/{second}/post").status_code == 200
    assert _task(client, 1)["status"] == "SHIPPED"
    assert _task(client, 3)["status"] == "SHIPPED"

    # отмена первой отгрузки: остаётся 7 шт — оба задания снова «Выпущено»
    as_role("ADMIN")
    assert client.post(f"/api/v1/shipments/{first}/unpost").status_code == 200
    assert _task(client, 1)["shipped_qty"] == "7"
    assert _task(client, 3)["shipped_qty"] == "0"
    assert _task(client, 1)["status"] == "RELEASED"
    assert _task(client, 3)["status"] == "RELEASED"


def test_linked_shipment_is_not_redistributed(client, as_role):
    """Отгрузка из карточки относится к своему заданию, даже если у того же
    продукта есть более раннее выпущенное задание."""
    _release_tasks_1_and_3(client, as_role)

    as_role("SALES")
    linked = _create_shipment(client, qty="5", task_id=3).json()["id"]
    assert client.post(f"/api/v1/shipments/{linked}/post").status_code == 200
    assert _task(client, 3)["status"] == "SHIPPED"
    assert _task(client, 1)["shipped_qty"] == "0"

    # отгрузка без привязки уходит только в незакрытое T-0001
    plain = _create_shipment(client, qty="8").json()["id"]
    assert client.post(f"/api/v1/shipments/{plain}/post").status_code == 200
    assert _task(client, 1)["shipped_qty"] == "8"
    assert _task(client, 3)["shipped_qty"] == "5"


def test_unpost_shipment_restores_task(client, as_role):
    """AC-13: отмена проведения отгрузки — ГП возвращается, задание → RELEASED."""
    as_role("PRODUCTION")
    _receive_and_release_task_1(client, as_role)
    as_role("SALES")
    doc_id = _create_shipment(client, qty="8", task_id=1).json()["id"]
    client.post(f"/api/v1/shipments/{doc_id}/post")
    client.post(f"/api/v1/shipments/{doc_id}/unpost")  # продажнику нельзя
    as_role("SALES")
    r = client.post(f"/api/v1/shipments/{doc_id}/unpost")
    assert r.status_code == 403
    as_role("ADMIN")
    r = client.post(f"/api/v1/shipments/{doc_id}/unpost")
    assert r.status_code == 200
    assert r.json()["status"] == "DRAFT"
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Стол офисный"]["qty"] == "10"
    as_role("PRODUCTION")
    task = client.get("/api/v1/tasks/1").json()
    assert task["status"] == "RELEASED"
    assert task["shipped_qty"] == "0"


def test_shipment_cancelled_number_not_reused(client, as_role):
    """BR-13: номера не переиспользуются."""
    _produce_10_tables(client, as_role)
    as_role("SALES")
    doc_id = _create_shipment(client, qty="2").json()["id"]
    assert client.post(f"/api/v1/shipments/{doc_id}/cancel").status_code == 200
    doc2 = _create_shipment(client, qty="2")
    assert doc2.json()["number"] != doc_id
    assert doc2.json()["number"].startswith("ОТ-")
