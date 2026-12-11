"""HTML-страницы Этапа 2: склад, движения, поступления, справочники, дашборд
закупщика (spec.md §5.1, §11, §13 шаг 1, AC-15; права §4.2/§4.3, BR-08).

Проверяется: рендер 200 по своим правам, отсечка чужих (403/303 через
AppError-обработчик), отсутствие денежных колонок у ролей без прав,
создание/проведение поступления через страницы, исчезновение дефицита
с дашборда закупщика после проведения.
"""
from __future__ import annotations

import re

from sqlalchemy import select

import app.db as app_db
from app.models import Counterparty, Nomenclature

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def _csrf(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, "csrf_token не найден в форме"
    return m.group(1)


def _ids(client):
    whs = client.get("/api/v1/warehouses").json()["items"]
    noms = client.get("/api/v1/nomenclature").json()["items"]
    cps = client.get("/api/v1/counterparties?type=SUPPLIER").json()["items"]
    return (
        {w["name"]: w["id"] for w in whs},
        {n["sku"]: n["id"] for n in noms},
        {c["name"]: c["id"] for c in cps},
    )


# --- Остатки /stock -------------------------------------------------------------

def test_stock_page_purchaser(client, as_role):
    """Закупщик: 200, видит «Ножку» с бейджем «ниже минимума» и деньги (§4.3)."""
    as_role("PURCHASER")
    r = client.get("/stock")
    assert r.status_code == 200
    assert "Ножка" in r.text
    assert "ниже минимума" in r.text
    assert 'class="table-danger"' in r.text  # строка ниже минимума выделена
    # деньги закупщику разрешены (MONEY_VIEW §4.3)
    assert "Средняя себестоимость" in r.text
    assert "₽" in r.text
    # склады закупщика — только материалы (ROLE_WAREHOUSE_SCOPES)
    assert "Склад материалов" in r.text
    assert "Склад готовой продукции" not in r.text


def test_stock_page_sales_no_money_columns(client, as_role):
    """Продажник: остатки ГП без денежных колонок (BR-09: колонок нет вообще)."""
    as_role("SALES")
    r = client.get("/stock")
    assert r.status_code == 200
    headers = [h.strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", r.text, flags=re.S)]
    assert not any("Себестоимость" in h or "Стоимость" in h for h in headers)
    body = r.text.split("<tbody", 1)[-1]
    assert "₽" not in body  # ни одной суммы в строках остатков


# --- Движения /stock/movements ---------------------------------------------------

def test_movements_page_storekeeper(client, as_role):
    as_role("STOREKEEPER")
    r = client.get("/stock/movements")
    assert r.status_code == 200
    # русские подписи типов движений (MOVEMENT_TYPE_RU)
    assert "Ввод остатков" in r.text
    assert "Ножка" in r.text


def test_movements_page_receipt_link_and_money(client, as_role):
    """После проведения — движение «Поступление» со ссылкой на документ."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": cps["ООО «Фурнитура»"], "warehouse_id": whs["Склад материалов"],
              "lines": [{"material_id": noms["MAT-002"], "qty": "20", "price": "250"}]},
    )
    receipt_id = r.json()["id"]
    client.post(f"/api/v1/receipts/{receipt_id}/post")
    as_role("STOREKEEPER")
    r = client.get("/stock/movements")
    assert r.status_code == 200
    assert "Поступление" in r.text
    assert f'href="/receipts/{receipt_id}"' in r.text
    # кладовщику себестоимость движений видна (§4.3)
    assert "Себестоимость" in r.text


# --- Поступления ----------------------------------------------------------------

def test_receipts_page_sales_forbidden(client, as_role):
    """Продажнику список поступлений недоступен (нет receipts.view)."""
    as_role("SALES")
    r = client.get("/receipts", follow_redirects=False)
    assert r.status_code in (303, 403)


def test_receipts_page_director_no_create_button(client, as_role):
    """Руководитель смотрит список, но кнопки создания нет (BR-12: только просмотр)."""
    as_role("DIRECTOR")
    r = client.get("/receipts")
    assert r.status_code == 200
    assert "Создать поступление" not in r.text
    assert "/receipts/new" not in r.text


def test_receipt_page_create_post_flow(client, as_role):
    """§13 шаг 1 через страницы: new → save → post-page; остаток изменился."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    page = client.get("/receipts/new")
    assert page.status_code == 200
    # prefill по material_id с дашборда
    prefill = client.get("/receipts/new", params={"material_id": noms["MAT-002"]})
    assert 'value="' not in prefill.text or 'selected' in prefill.text
    r = client.post(
        "/receipts/new/save",
        data={
            "csrf_token": _csrf(page.text),
            "doc_date": "2026-12-09",
            "supplier_id": str(cps["ООО «Фурнитура»"]),
            "warehouse_id": str(whs["Склад материалов"]),
            "comment": "демо закупка",
            "material_id": str(noms["MAT-002"]),
            "qty": "20",
            "price": "250",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert r.headers["location"].startswith("/receipts/")
    receipt_id = r.headers["location"].rsplit("/", 1)[-1]

    card = client.get(f"/receipts/{receipt_id}")
    assert card.status_code == 200
    assert "Черновик" in card.text
    assert "Сохранить черновик" in card.text

    # проведение через страницу-роут
    card = client.get(f"/receipts/{receipt_id}")
    r2 = client.post(
        f"/receipts/{receipt_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    # остаток через API: 30 + 20 = 50, средняя 220 (§8.2)
    r3 = client.get("/api/v1/stock", params={"q": "Ножка"})
    row = next(x for x in r3.json()["items"] if x["sku"] == "MAT-002")
    assert row["qty"] == "50"
    assert row["avg_cost"] == "220.0000"
    assert row["is_below_min"] is False


def test_receipt_posted_card_readonly(client, as_role):
    """Проведённый документ — read-only: disabled, кнопок save/провести нет."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": cps["ООО «Дерево»"], "warehouse_id": whs["Склад материалов"],
              "lines": [{"material_id": noms["MAT-001"], "qty": "1", "price": "100"}]},
    )
    rid = r.json()["id"]
    client.post(f"/api/v1/receipts/{rid}/post")
    card = client.get(f"/receipts/{rid}")
    assert card.status_code == 200
    assert "Проведен" in card.text
    assert "Сохранить черновик" not in card.text
    assert "Провести" not in card.text
    assert "disabled" in card.text
    # закупщик — не админ: кнопки отмены проведения нет (BR-06)
    assert "Отменить проведение" not in card.text


def test_receipt_cancel_page(client, as_role):
    """Черновик можно отменить со страницы; статус CANCELLED."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": cps["ООО «Дерево»"], "warehouse_id": whs["Склад материалов"],
              "lines": [{"material_id": noms["MAT-003"], "qty": "5", "price": "2"}]},
    )
    rid = r.json()["id"]
    card = client.get(f"/receipts/{rid}")
    r2 = client.post(
        f"/receipts/{rid}/cancel-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    assert r2.headers["location"] == "/receipts"
    doc = client.get(f"/api/v1/receipts/{rid}").json()
    assert doc["status"] == "CANCELLED"


# --- Дашборд закупщика (FR-28, §13 шаг 1) ----------------------------------------

def test_purchaser_dashboard_deficit_disappears_after_post(client, as_role):
    """До поступления: «Ножка» с дефицитом 10; после — строки нет (§13 шаг 1)."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)

    dash = client.get("/")
    assert dash.status_code == 200
    assert "Ножка" in dash.text
    assert "Материалы ниже минимального остатка" in dash.text
    assert re.search(r">\s*10\s*шт<", dash.text), "дефицит 10 шт не найден"
    assert "Создать поступление" in dash.text

    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": cps["ООО «Фурнитура»"], "warehouse_id": whs["Склад материалов"],
              "lines": [{"material_id": noms["MAT-002"], "qty": "20", "price": "250"}]},
    )
    assert r.status_code == 201
    assert client.post(f"/api/v1/receipts/{r.json()['id']}/post").status_code == 200

    dash2 = client.get("/")
    assert "Ножка" not in dash2.text  # предупреждение исчезло
    assert "пределах нормы" in dash2.text
    # виджеты истории: последние закупки и топ поставщиков
    assert "Последние закупки" in dash2.text
    assert "ПН-2026-" in dash2.text
    assert "Топ поставщиков" in dash2.text
    assert "Фурнитура" in dash2.text
    assert "5 000,00 ₽" in dash2.text


# --- Справочники ----------------------------------------------------------------

def test_nomenclature_page_purchaser_forced_material(client, as_role):
    """Закупщик создаёт материал; попытка подсунуть PRODUCT режется сервером."""
    as_role("PURCHASER")
    r = client.get("/nomenclature")
    assert r.status_code == 200
    assert "Столешница" in r.text
    assert "Добавить" in r.text
    r2 = client.post(
        "/nomenclature/create",
        data={"csrf_token": _csrf(r.text), "name": "Петля", "sku": "MAT-100",
              "unit": "шт", "type": "PRODUCT"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    with app_db.SessionLocal() as s:
        nom = s.scalars(select(Nomenclature).where(Nomenclature.sku == "MAT-100")).one()
        assert nom.type == "MATERIAL"  # жестко по правам роли (FR-01)


def test_nomenclature_page_sales_no_create(client, as_role):
    """Продажник видит только ГП, кнопки добавления нет (нет manage-прав)."""
    as_role("SALES")
    r = client.get("/nomenclature")
    assert r.status_code == 200
    assert "Стол офисный" in r.text
    assert "Ножка" not in r.text  # материалы продажнику не видны
    assert "Добавить" not in r.text


def test_counterparties_page_purchaser_create_supplier(client, as_role):
    """Закупщик: только поставщики; созданный контрагент — supplier, не customer."""
    as_role("PURCHASER")
    r = client.get("/counterparties")
    assert r.status_code == 200
    assert "ООО «Дерево»" in r.text
    assert "ООО «Офис-Стиль»" not in r.text  # покупателей закупщику не отдают
    r2 = client.post(
        "/counterparties/create",
        data={"csrf_token": _csrf(r.text), "name": "ООО «Новый поставщик»",
              "inn": "7700000099", "is_customer": "1"},  # попытка покупателя
        follow_redirects=False,
    )
    assert r2.status_code == 303
    with app_db.SessionLocal() as s:
        cp = s.scalars(
            select(Counterparty).where(Counterparty.name == "ООО «Новый поставщик»")
        ).one()
        assert cp.is_supplier is True and cp.is_customer is False


def test_counterparties_page_sales_forbidden_create(client, as_role):
    """Продажник видит покупателей; POST без соответствующего manage недоступен."""
    as_role("SALES")
    r = client.get("/counterparties")
    assert r.status_code == 200
    assert "ООО «Офис-Стиль»" in r.text
    assert "ООО «Дерево»" not in r.text  # поставщиков продажнику не отдают
    r2 = client.post(
        "/counterparties/create",
        data={"csrf_token": _csrf(r.text), "name": "ООО «Хакер»", "is_supplier": "1"},
        follow_redirects=False,
    )
    assert r2.status_code in (303, 403)


def test_stock_rules_page_update(client, as_role):
    """Мин. остатки: страница доступна закупщику, inline-форма обновляет правило."""
    as_role("PURCHASER")
    r = client.get("/stock-rules")
    assert r.status_code == 200
    assert "Ножка" in r.text
    rules = client.get("/api/v1/stock-rules").json()["items"]
    rule = next(x for x in rules if x["sku"] == "MAT-002")
    r2 = client.post(
        "/stock-rules/update",
        data={"csrf_token": _csrf(r.text), "nomenclature_id": str(rule["nomenclature_id"]),
              "warehouse_id": str(rule["warehouse_id"]), "min_qty": "35"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    rules2 = client.get("/api/v1/stock-rules").json()["items"]
    rule2 = next(x for x in rules2 if x["sku"] == "MAT-002")
    assert rule2["min_qty"] == "35"


def test_stock_rules_sales_forbidden(client, as_role):
    """У продажника нет stock_rules.manage — страница недоступна."""
    as_role("SALES")
    r = client.get("/stock-rules", follow_redirects=False)
    assert r.status_code in (303, 403)
