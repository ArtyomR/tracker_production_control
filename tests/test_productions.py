"""Производство: спецификации, доступность, выпуск, канбан
(spec.md AC-04, AC-05, AC-19, AC-17, FR-03/04/13..18, BR-11/BR-14)."""
from __future__ import annotations

import threading

import pytest


def _receive_legs(client, as_role, qty="20", price="250"):
    """Провести поступление ножек (§13 шаг 1) от имени закупщика.
    material 2 = Ножка, supplier 2 = ООО «Фурнитура», warehouse 1 = материалы."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={
            "supplier_id": 2,
            "warehouse_id": 1,
            "lines": [{"material_id": 2, "qty": qty, "price": price}],
        },
    )
    assert r.status_code == 201, r.text
    receipt_id = r.json()["id"]
    assert client.post(f"/api/v1/receipts/{receipt_id}/post").status_code == 200
    as_role("PRODUCTION")


def _create_production(client, qty="10", spec_id=1, source=1, target=3):
    r = client.post(
        "/api/v1/productions",
        json={
            "specification_id": spec_id,
            "qty": qty,
            "source_warehouse_id": source,
            "target_warehouse_id": target,
        },
    )
    return r


# --- Спецификации и доступность -------------------------------------------------

def test_spec_planned_cost_hidden_from_production(client, as_role):
    """BR-11: производственник не видит плановую себестоимость (поле отсутствует)."""
    as_role("PRODUCTION")
    r = client.get("/api/v1/specifications")
    assert r.status_code == 200
    spec = r.json()["items"][0]
    assert "planned_unit_cost" not in spec
    assert spec["items"][0]["qty_per_unit"] == "1"  # состав виден
    as_role("ADMIN")
    spec = client.get("/api/v1/specifications").json()["items"][0]
    assert spec["planned_unit_cost"] == "2020.00"  # 1×1200 + 4×200 + 10×2


def test_availability_max_producible(client, as_role):
    """§13 шаг 2: до поступления максимум 7 столов, после — 10."""
    as_role("PRODUCTION")
    r = client.get("/api/v1/specifications/1/availability")
    assert r.status_code == 200
    assert r.json()["max_producible"] == "7"
    assert all("unit_cost" not in line for line in r.json()["lines"])  # BR-11

    _receive_legs(client, as_role)
    r = client.get("/api/v1/specifications/1/availability", params={"qty": "10"})
    data = r.json()
    assert data["max_producible"] == "10"
    assert data["can_produce"] is True
    rows = {line["name"]: line for line in data["lines"]}
    assert rows["Столешница"]["required_qty"] == "10"
    assert rows["Столешница"]["stock"] == "10"
    assert rows["Ножка"]["required_qty"] == "40"
    assert rows["Ножка"]["stock"] == "50"
    assert rows["Ножка"]["shortage"] == "0"
    assert "planned" not in data  # BR-11: производственнику деньги недоступны
    as_role("ADMIN")
    data = client.get("/api/v1/specifications/1/availability", params={"qty": "10"}).json()
    assert data["planned"]["total_cost"] == "21000.00"  # 10×1200 + 40×220 + 100×2


def test_availability_shortage_details(client, as_role):
    as_role("PRODUCTION")
    r = client.get("/api/v1/specifications/1/availability", params={"qty": "12"})
    data = r.json()
    assert data["can_produce"] is False
    rows = {line["name"]: line for line in data["lines"]}
    assert rows["Столешница"]["shortage"] == "2"
    assert rows["Шуруп"]["shortage"] == "20"


# --- AC-04: блокировка выпуска при нехватке --------------------------------------

def test_ac04_production_blocked_without_materials(client, as_role):
    """AC-04: выпуск 10 столов при 30 ножках → 409, остатки не меняются, DRAFT."""
    as_role("PRODUCTION")
    r = _create_production(client)
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    assert r.json()["status"] == "DRAFT"
    assert r.json()["number"].startswith("ПР-")

    r = client.post(f"/api/v1/productions/{doc_id}/post")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "INSUFFICIENT_STOCK"
    assert "Остаток: 30 шт" in err["message"]
    assert "требуется: 40 шт" in err["message"]
    names = {d["nomenclature"] for d in err["details"]}
    assert "Ножка" in names

    # документ остался черновиком, остатки не изменились
    doc = client.get(f"/api/v1/productions/{doc_id}").json()
    assert doc["status"] == "DRAFT"
    stock = client.get("/api/v1/stock", params={"q": "Столешница"}).json()["items"]
    assert stock[0]["qty"] == "10"


# --- AC-05: успешный выпуск ------------------------------------------------------

def test_ac05_production_post_full_cycle(client, as_role):
    """AC-05: после поступления выпуск 10 столов — списание, ГП, себестоимость."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    doc_id = _create_production(client).json()["id"]
    r = client.post(f"/api/v1/productions/{doc_id}/post")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "POSTED"

    stock = {
        x["name"]: x for x in client.get("/api/v1/stock").json()["items"]
    }
    assert stock["Столешница"]["qty"] == "0"
    assert stock["Ножка"]["qty"] == "10"
    assert stock["Шуруп"]["qty"] == "0"
    as_role("ADMIN")  # ГП видна только со склада готовой продукции (scope роли)
    stock = {
        x["name"]: x for x in client.get("/api/v1/stock").json()["items"]
    }
    table = stock["Стол офисный"]
    assert table["qty"] == "10"
    assert table["avg_cost"] == "2100.0000"  # §8.3: 21000 / 10
    assert table["value"] == "21000.00"

    doc = client.get(f"/api/v1/productions/{doc_id}").json()
    assert doc["material_cost"] == "21000.00"
    assert doc["unit_cost"] == "2100.0000"
    assert doc["total_cost"] == "21000.00"
    # снимок цен в строках (FR-17)
    lines = {l["name"]: l for l in doc["lines"]}
    assert lines["Ножка"]["unit_cost"] == "220.0000"
    assert lines["Ножка"]["amount"] == "8800.00"


def test_production_money_hidden_from_production_role(client, as_role):
    """BR-11: производственник не видит деньги в карточке выпуска."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    doc_id = _create_production(client).json()["id"]
    client.post(f"/api/v1/productions/{doc_id}/post")
    doc = client.get(f"/api/v1/productions/{doc_id}").json()
    for key in ("material_cost", "unit_cost", "total_cost"):
        assert key not in doc
    assert all("unit_cost" not in line and "amount" not in line for line in doc["lines"])
    # кладовщик (П) видит себестоимость (§4.3)
    as_role("STOREKEEPER")
    doc = client.get(f"/api/v1/productions/{doc_id}").json()
    assert doc["total_cost"] == "21000.00"


def test_ac04_repeated_run_blocked_when_no_materials(client, as_role):
    """После выпуска 10 столов повторный выпуск невозможен: столешницы 0."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    doc_id = _create_production(client).json()["id"]
    assert client.post(f"/api/v1/productions/{doc_id}/post").status_code == 200
    doc2 = _create_production(client)
    assert doc2.status_code == 201
    r = client.post(f"/api/v1/productions/{doc2.json()['id']}/post")
    assert r.status_code == 409
    assert "Столешница" in r.json()["error"]["message"]


def test_production_unpost_admin(client, as_role):
    """Отмена выпуска: материалы возвращаются, ГП уходит (AC-13-паттерн)."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    doc_id = _create_production(client).json()["id"]
    client.post(f"/api/v1/productions/{doc_id}/post")
    as_role("PRODUCTION")
    r = client.post(f"/api/v1/productions/{doc_id}/unpost")
    assert r.status_code == 403  # не админ
    as_role("ADMIN")
    r = client.post(f"/api/v1/productions/{doc_id}/unpost")
    assert r.status_code == 200
    assert r.json()["status"] == "DRAFT"
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Столешница"]["qty"] == "10"
    assert stock["Ножка"]["qty"] == "50"
    assert stock["Шуруп"]["qty"] == "100"
    assert stock["Стол офисный"]["qty"] == "0"


# --- FR-04: версии спецификаций --------------------------------------------------

def test_spec_version_on_edit_used_spec(client, as_role):
    """FR-04: изменение использованной спецификации создаёт версию 2."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    doc_id = _create_production(client).json()["id"]
    client.post(f"/api/v1/productions/{doc_id}/post")
    # меняю норму шурупов: 10 → 12
    items = client.get("/api/v1/specifications/1").json()["items"]
    new_items = [
        {"material_id": i["material_id"], "qty_per_unit": "12" if i["name"] == "Шуруп" else i["qty_per_unit"]}
        for i in items
    ]
    r = client.patch("/api/v1/specifications/1", json={"items": new_items})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2
    assert r.json()["status"] == "ACTIVE"
    specs = client.get("/api/v1/specifications").json()["items"]
    v1 = [s for s in specs if s["version"] == 1]
    assert v1 and v1[0]["status"] == "ARCHIVED"


def test_storekeeper_cannot_edit_spec(client, as_role):
    """AC-09/BR-10: кладовщик не меняет спецификации."""
    as_role("STOREKEEPER")
    r = client.get("/api/v1/specifications")
    assert r.status_code == 200  # просмотр доступен
    r = client.patch("/api/v1/specifications/1", json={"name": "Взлом"})
    assert r.status_code == 403


# --- AC-19: канбан ---------------------------------------------------------------

def test_ac19_kanban_blocked_then_allowed(client, as_role):
    """AC-19: T-0002 не переходит (дефицит 2 столешницы, 20 шурупов);
    T-0001 после поступления переходит в «Готово к производству»."""
    as_role("PRODUCTION")
    board = client.get("/api/v1/kanban").json()
    tasks = {t["number"]: t for col in board["columns"] for t in col["tasks"]}
    assert tasks["T-0001"]["available"] is False
    assert tasks["T-0002"]["available"] is False
    assert tasks["T-0003"]["status"] == "READY"
    # T-0001 на 10 шт: столешниц хватает (10), ножек нет (нужно 40, есть 30) — §12.7
    assert "Ножка" in tasks["T-0001"]["shortage_summary"]
    assert "Столешница" in tasks["T-0002"]["shortage_summary"]
    assert "Шуруп" in tasks["T-0002"]["shortage_summary"]

    # T-0002: попытка перехода → 409 со всеми дефицитами
    r = client.post("/api/v1/tasks/2/transition", json={"to": "READY"})
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "INSUFFICIENT_STOCK"
    details = {d["nomenclature"]: d for d in err["details"]}
    assert details["Столешница"]["available"] == "10" and details["Столешница"]["required"] == "12"
    assert details["Шуруп"]["available"] == "100" and details["Шуруп"]["required"] == "120"
    # карточка осталась в «Новое»
    board = client.get("/api/v1/kanban").json()
    tasks = {t["number"]: t for col in board["columns"] for t in col["tasks"]}
    assert tasks["T-0002"]["status"] == "NEW"

    # T-0001: до поступления тоже блокирована (нужно 40 ножек, есть 30)
    r = client.post("/api/v1/tasks/1/transition", json={"to": "READY"})
    assert r.status_code == 409

    _receive_legs(client, as_role)
    r = client.post("/api/v1/tasks/1/transition", json={"to": "READY"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "READY"


def test_kanban_full_flow_ready_to_released(client, as_role):
    """FR-36: READY → IN_WORK создаёт черновик выпуска; RELEASED проводит его."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    assert client.post("/api/v1/tasks/1/transition", json={"to": "READY"}).status_code == 200
    r = client.post("/api/v1/tasks/1/transition", json={"to": "IN_WORK"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "IN_WORK"
    assert r.json()["production_number"].startswith("ПР-")
    production_id = r.json()["production_id"]
    draft = client.get(f"/api/v1/productions/{production_id}").json()
    assert draft["status"] == "DRAFT"
    assert draft["qty"] == "10"
    # переход в «Выпущено» проводит выпуск
    r = client.post("/api/v1/tasks/1/transition", json={"to": "RELEASED"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RELEASED"
    posted = client.get(f"/api/v1/productions/{production_id}").json()
    assert posted["status"] == "POSTED"
    as_role("ADMIN")
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Стол офисный"]["qty"] == "10"


def test_kanban_permissions(client, as_role):
    """Матрица: продажник не двигает NEW→READY; кладовщик не видит канбан."""
    as_role("SALES")
    assert client.get("/api/v1/kanban").status_code == 200  # доска видна (Да)
    r = client.post("/api/v1/tasks/1/transition", json={"to": "READY"})
    assert r.status_code == 403
    as_role("STOREKEEPER")
    assert client.get("/api/v1/kanban").status_code == 403
    as_role("DIRECTOR")
    assert client.get("/api/v1/kanban").status_code == 200  # П


# --- AC-17: конкурентное проведение ----------------------------------------------

def test_ac17_concurrent_productions(client, as_role):
    """AC-17: два одновременных выпуска на 10 столов — один успех, второй 409."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)  # ножек 50 → максимум ровно 10 столов (лимит столешниц/шурупов)
    docs = []
    for _ in range(2):
        r = _create_production(client)
        assert r.status_code == 201
        docs.append(r.json()["id"])

    barrier = threading.Barrier(2)
    results = {}

    def _post(doc_id):
        barrier.wait()
        results[doc_id] = client.post(f"/api/v1/productions/{doc_id}/post").status_code

    threads = [threading.Thread(target=_post, args=(d,)) for d in docs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    statuses = sorted(results.values())
    assert statuses == [200, 409], results
    as_role("ADMIN")  # склад ГП не входит в scope производственника
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Стол офисный"]["qty"] == "10"
    assert stock["Столешница"]["qty"] == "0"
