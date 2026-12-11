"""Справочники ядра: CRUD, scope по ролям, ограничения (FR-01..FR-07, AC-08 частично)."""
from __future__ import annotations


# --- Номенклатура ---------------------------------------------------------------

def test_purchaser_sees_only_materials(client, as_role):
    as_role("PURCHASER")
    r = client.get("/api/v1/nomenclature")
    assert r.status_code == 200
    types = {x["type"] for x in r.json()["items"]}
    assert types == {"MATERIAL"}
    # явный запрос ГП — 403
    assert client.get("/api/v1/nomenclature?type=PRODUCT").status_code == 403


def test_sales_sees_only_products(client, as_role):
    as_role("SALES")
    r = client.get("/api/v1/nomenclature")
    assert r.status_code == 200
    types = {x["type"] for x in r.json()["items"]}
    assert types == {"PRODUCT"}
    assert client.get("/api/v1/nomenclature?type=MATERIAL").status_code == 403


def test_purchaser_cannot_create_product(client, as_role):
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/nomenclature",
        json={"name": "Шкаф", "sku": "PRD-999", "type": "PRODUCT", "unit": "шт"},
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"


def test_admin_creates_nomenclature_duplicate_sku_422(client, as_role):
    as_role("ADMIN")
    r = client.post(
        "/api/v1/nomenclature",
        json={"name": "Полка", "sku": "MAT-001", "type": "MATERIAL", "unit": "шт"},
    )
    assert r.status_code == 422
    assert "Артикул" in r.json()["error"]["message"]


def test_nomenclature_type_change_used_409(client, as_role):
    """BR-25: тип использованной номенклатуры менять нельзя (движения OPENING есть)."""
    as_role("ADMIN")
    items = client.get("/api/v1/nomenclature").json()["items"]
    tabletop = next(x for x in items if x["sku"] == "MAT-001")
    r = client.patch(f"/api/v1/nomenclature/{tabletop['id']}", json={"type": "PRODUCT"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "NOMENCLATURE_IN_USE"


def test_storekeeper_cannot_create_nomenclature(client, as_role):
    as_role("STOREKEEPER")
    r = client.post(
        "/api/v1/nomenclature",
        json={"name": "Х", "sku": "X-1", "type": "MATERIAL", "unit": "шт"},
    )
    assert r.status_code == 403


# --- Контрагенты ----------------------------------------------------------------

def test_purchaser_sees_only_suppliers(client, as_role):
    as_role("PURCHASER")
    r = client.get("/api/v1/counterparties")
    assert r.status_code == 200
    names = {x["name"] for x in r.json()["items"]}
    assert names == {"ООО «Дерево»", "ООО «Фурнитура»"}


def test_sales_creates_customer(client, as_role):
    as_role("SALES")
    r = client.post(
        "/api/v1/counterparties",
        json={"name": "ООО «Клиент»", "inn": "7700000009", "is_customer": True},
    )
    assert r.status_code == 201
    assert r.json()["is_customer"] is True and r.json()["is_supplier"] is False


def test_sales_cannot_see_suppliers(client, as_role):
    as_role("SALES")
    assert client.get("/api/v1/counterparties?type=SUPPLIER").status_code == 403


def test_production_no_counterparties(client, as_role):
    as_role("PRODUCTION")
    assert client.get("/api/v1/counterparties").status_code == 403


# --- Пользователи ----------------------------------------------------------------

def test_users_admin_only(client, as_role):
    as_role("SALES")
    assert client.get("/api/v1/users").status_code == 403
    as_role("ADMIN")
    r = client.get("/api/v1/users")
    assert r.status_code == 200
    assert len(r.json()["items"]) == 6


def test_admin_blocks_user(client, as_role):
    as_role("ADMIN")
    users = client.get("/api/v1/users").json()["items"]
    sales_user = next(u for u in users if u["login"] == "sales")
    r = client.patch(f"/api/v1/users/{sales_user['id']}", json={"is_active": False})
    assert r.status_code == 200
    # заблокированный не может войти
    r = client.post("/api/v1/auth/switch", json={"role": "SALES"})
    assert r.status_code == 422


# --- Склады и минимальные остатки -------------------------------------------------

def test_warehouses_readable_by_all_authorized(client, as_role):
    as_role("PRODUCTION")
    r = client.get("/api/v1/warehouses")
    assert r.status_code == 200
    names = {w["name"] for w in r.json()["items"]}
    assert names == {"Склад материалов", "Производственный цех", "Склад готовой продукции"}
    # создание — только админ
    r = client.post("/api/v1/warehouses", json={"name": "Х", "type": "WORKSHOP"})
    assert r.status_code == 403


def test_stock_rules_upsert(client, as_role):
    as_role("PURCHASER")
    noms = client.get("/api/v1/nomenclature").json()["items"]
    legs = next(x for x in noms if x["sku"] == "MAT-002")
    whs = client.get("/api/v1/warehouses").json()["items"]
    workshop = next(w for w in whs if w["type"] == "WORKSHOP")
    r = client.put(
        "/api/v1/stock-rules",
        json={"nomenclature_id": legs["id"], "warehouse_id": workshop["id"], "min_qty": "5"},
    )
    assert r.status_code == 200
    r = client.put(
        "/api/v1/stock-rules",
        json={"nomenclature_id": legs["id"], "warehouse_id": workshop["id"], "min_qty": "7"},
    )
    assert r.status_code == 200
    rules = client.get("/api/v1/stock-rules").json()["items"]
    pair = [x for x in rules if x["warehouse_id"] == workshop["id"]]
    assert len(pair) == 1 and pair[0]["min_qty"] == "7"


def test_sales_no_stock_rules(client, as_role):
    as_role("SALES")
    assert client.get("/api/v1/stock-rules").status_code == 403
