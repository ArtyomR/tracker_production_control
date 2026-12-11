"""HTML-страницы Этапов 4–5: отгрузки, перемещения, инвентаризация,
дашборды ролей и админка (spec.md §5.2, §5.4, §5.5, §11.2, §13 шаги 3–7/9,
FR-19..FR-26, FR-29..FR-32, FR-42..FR-45; права §4.2/§4.3, BR-09/BR-11/BR-12).

Проверяется: денежная видимость карточек/списков по ролям (без запрещенных
полей в HTML вообще), поток отгрузки через страницы с жестким контролем
остатка (AC-06/AC-07), перемещение и инвентаризация через страницы
(AC-21/AC-22), виджеты дашбордов (в т.ч. без денег у производственника),
сброс демо со страницы, управление пользователями и журнал аудита.
"""
from __future__ import annotations

import re

import app.db as app_db
from sqlalchemy import select

from app.models import User

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def _csrf(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, "csrf_token не найден в форме"
    return m.group(1)


def _ids(client):
    whs = client.get("/api/v1/warehouses").json()["items"]
    noms = client.get("/api/v1/nomenclature").json()["items"]
    cps = client.get("/api/v1/counterparties?type=CUSTOMER").json()["items"]
    return (
        {w["name"]: w["id"] for w in whs},
        {n["sku"]: n["id"] for n in noms},
        {c["name"]: c["id"] for c in cps},
    )


def _user_id(login: str) -> int:
    with app_db.SessionLocal() as s:
        return s.scalars(select(User).where(User.login == login)).one().id


def _prepare_demo_day(client, as_role):
    """§13 шаги 1–3 через API: закупка ножек, выпуск 10 столов, отгрузка 8 шт."""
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


def _product_qty(client, sku: str = "PRD-001") -> str:
    rows = client.get("/api/v1/stock").json()["items"]
    return next(x["qty"] for x in rows if x["sku"] == sku)


# --- Отгрузки: денежная видимость (BR-09, §4.3) ---------------------------------

def test_shipment_card_money_visibility(client, as_role):
    """Продажник — цена/выручка без себестоимости и маржи; кладовщик — только
    количества и расходный ордер; руководитель — себестоимость/маржа/ТОРГ-12."""
    _prepare_demo_day(client, as_role)
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "8", "price": "3500"}]},
    )
    shipment_id = r.json()["id"]
    client.post(f"/api/v1/shipments/{shipment_id}/post")

    # продажник: список с выручкой, но без себестоимости/маржи
    as_role("SALES")
    listing = client.get("/shipments")
    assert listing.status_code == 200
    assert "28 000,00 ₽" in listing.text
    assert "Выручка" in listing.text
    assert "Себестоимость" not in listing.text
    assert "Маржа" not in listing.text
    assert "16 800" not in listing.text

    card = client.get(f"/shipments/{shipment_id}")
    assert card.status_code == 200
    assert "Проведен" in card.text
    assert "Цена продажи" in card.text
    assert "28 000,00 ₽" in card.text
    assert "Себестоимость" not in card.text
    assert "Маржа" not in card.text
    assert "16 800" not in card.text

    # кладовщик: в строках списка ни одной суммы, ТОРГ-12 недоступна (§4.3)
    as_role("STOREKEEPER")
    listing = client.get("/shipments")
    assert listing.status_code == 200
    body = listing.text.split("<tbody", 1)[-1]
    assert "₽" not in body
    assert "ТОРГ-12" not in listing.text

    card = client.get(f"/shipments/{shipment_id}")
    assert card.status_code == 200
    assert "8 шт" in card.text  # количества видны
    assert "₽" not in card.text  # денег нет вообще
    assert "ТОРГ-12" not in card.text
    assert "Расходный ордер" in card.text

    # руководитель: полные деньги
    as_role("DIRECTOR")
    card = client.get(f"/shipments/{shipment_id}")
    assert card.status_code == 200
    assert "Маржа" in card.text
    assert "16 800,00 ₽" in card.text
    assert "11 200,00 ₽" in card.text
    assert "40,00 %" in card.text
    assert "ТОРГ-12" in card.text


# --- Отгрузки: поток через страницы (§13 шаг 3, AC-06/AC-07) ---------------------

def test_shipment_flow_via_pages(client, as_role):
    """new → save → карточка → провести 12 при 10 (отказ «Остаток: 10 шт»),
    затем 8 шт — успех; остаток ГП через API равен 2."""
    _prepare_demo_day(client, as_role)
    as_role("SALES")
    page = client.get("/shipments/new")
    assert page.status_code == 200

    base = {
        "csrf_token": _csrf(page.text),
        "doc_date": "2026-12-09",
        "customer_id": "3",
        "warehouse_id": "3",
        "comment": "демо продажа",
    }
    r = client.post(
        "/shipments/new/save", data={**base, "product_id": "4", "qty": "12", "price": "3500"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    shipment_id = r.headers["location"].rsplit("/", 1)[-1]

    card = client.get(f"/shipments/{shipment_id}")
    assert card.status_code == 200
    assert "Черновик" in card.text
    assert "Провести" in card.text

    # проведение при остатке 10: жесткий контроль (AC-06)
    r2 = client.post(
        f"/shipments/{shipment_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=True,
    )
    assert r2.status_code == 200
    assert "Недостаточно" in r2.text
    assert "Остаток: 10 шт" in r2.text
    assert "требуется: 12 шт" in r2.text
    assert _product_qty(client) == "10"  # остатки не изменились

    # исправляем на 8 и проводим (AC-07)
    page = client.get(f"/shipments/{shipment_id}")
    r3 = client.post(
        f"/shipments/{shipment_id}/save",
        data={**base, "csrf_token": _csrf(page.text), "version": "1",
              "product_id": "4", "qty": "8", "price": "3500"},
        follow_redirects=False,
    )
    assert r3.status_code == 303
    card = client.get(f"/shipments/{shipment_id}")
    r4 = client.post(
        f"/shipments/{shipment_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r4.status_code == 303
    assert _product_qty(client) == "2"  # §13 шаг 3: ГП осталось 2

    # проведенный документ read-only
    card = client.get(f"/shipments/{shipment_id}")
    assert "Проведен" in card.text
    assert "Сохранить черновик" not in card.text


# --- Перемещения (§13 шаг 7, AC-21) -----------------------------------------------

def _transfer_five_legs(client, as_role):
    """Поступление 20 ножек и перемещение 5 шт в цех через страницы."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
    )
    client.post(f"/api/v1/receipts/{r.json()['id']}/post")
    as_role("STOREKEEPER")
    page = client.get("/transfers/new")
    assert page.status_code == 200
    r2 = client.post(
        "/transfers/new/save",
        data={"csrf_token": _csrf(page.text), "doc_date": "2026-12-09",
              "from_warehouse_id": "1", "to_warehouse_id": "2", "comment": "",
              "nomenclature_id": "2", "qty": "5"},
        follow_redirects=False,
    )
    assert r2.status_code == 303, r2.text
    transfer_id = r2.headers["location"].rsplit("/", 1)[-1]
    card = client.get(f"/transfers/{transfer_id}")
    assert card.status_code == 200
    r3 = client.post(
        f"/transfers/{transfer_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r3.status_code == 303
    return transfer_id


def test_transfer_flow_via_pages(client, as_role):
    """AC-21: после проведения — материалы 45, цех 5 (через страницу /stock)."""
    transfer_id = _transfer_five_legs(client, as_role)

    # проведенный документ read-only с себестоимостью строк
    card = client.get(f"/transfers/{transfer_id}")
    assert card.status_code == 200
    assert "Проведен" in card.text
    assert "Сохранить черновик" not in card.text
    assert "220,0000 ₽" in card.text  # средняя источника перенесена
    assert "1 100,00 ₽" in card.text  # 5 × 220

    # страница остатков: 45 на материалах, 5 в цехе
    stock = client.get("/stock")
    assert stock.status_code == 200
    assert "Производственный цех" in stock.text
    assert "45 шт" in stock.text
    assert "5 шт" in stock.text
    rows = client.get("/api/v1/stock").json()["items"]
    legs = {x["warehouse"]: x["qty"] for x in rows if x["sku"] == "MAT-002"}
    assert legs["Склад материалов"] == "45"
    assert legs["Производственный цех"] == "5"


# --- Инвентаризация (§13 шаг 7, AC-22, BR-24) --------------------------------------

def test_adjustment_flow_via_pages(client, as_role):
    """Учет 5, факт 4 → списание 1 ножки по 220 ₽; в цехе 4; минус невозможен."""
    _transfer_five_legs(client, as_role)

    page = client.get("/adjustments/new")
    assert page.status_code == 200
    assert "для дооприходования при нулевом остатке" in page.text

    # BR-24: отрицательный факт отклоняется с плашкой ошибки
    r_neg = client.post(
        "/adjustments/new/save",
        data={"csrf_token": _csrf(page.text), "doc_date": "2026-12-09",
              "warehouse_id": "2", "comment": "", "nomenclature_id": "2",
              "fact_qty": "-1", "unit_cost": ""},
        follow_redirects=True,
    )
    assert "Количество должно быть больше нуля" in r_neg.text

    r = client.post(
        "/adjustments/new/save",
        data={"csrf_token": _csrf(page.text), "doc_date": "2026-12-09",
              "warehouse_id": "2", "comment": "пересчет цеха",
              "nomenclature_id": "2", "fact_qty": "4", "unit_cost": ""},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    adjustment_id = r.headers["location"].rsplit("/", 1)[-1]

    card = client.get(f"/adjustments/{adjustment_id}")
    assert card.status_code == 200
    assert "Черновик" in card.text
    assert "Расхождение" in card.text
    assert "5 шт" in card.text  # учетное количество

    r2 = client.post(
        f"/adjustments/{adjustment_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r2.status_code == 303

    card = client.get(f"/adjustments/{adjustment_id}")
    assert card.status_code == 200
    assert "Проведен" in card.text
    assert "-1" in card.text  # расхождение факт − учет
    assert "220,0000 ₽" in card.text  # списание по средней цеха
    assert "220,00 ₽" in card.text  # сумма строки = 1 × 220

    rows = client.get("/api/v1/stock").json()["items"]
    legs = {x["warehouse"]: x["qty"] for x in rows if x["sku"] == "MAT-002"}
    assert legs["Склад материалов"] == "45"  # материалы не тронуты
    assert legs["Производственный цех"] == "4"


# --- Дашборды ролей (FR-29..FR-32, §13 шаг 4) ---------------------------------------

def test_storekeeper_dashboard_widgets(client, as_role):
    """FR-29: черновики к приемке/подтверждению со ссылками и поиск остатков."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "5", "price": "200"}]},
    )
    receipt_id = r.json()["id"]
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "1", "price": "100"}]},
    )
    shipment_id = r.json()["id"]

    as_role("STOREKEEPER")
    dash = client.get("/")
    assert dash.status_code == 200
    assert "К приемке" in dash.text
    assert "К подтверждению" in dash.text
    assert f'href="/receipts/{receipt_id}"' in dash.text
    assert f'href="/shipments/{shipment_id}"' in dash.text
    assert 'action="/stock"' in dash.text and 'name="q"' in dash.text
    body = dash.text.split("<tbody", 1)[-1] if "<tbody" in dash.text else dash.text
    assert "₽" not in body  # §4.3: без денежных полей


def test_production_dashboard_no_money(client, as_role):
    """FR-30/BR-11: индикаторы и максимум выпуска, кнопка запуска; без денег."""
    as_role("PRODUCTION")
    dash = client.get("/")
    assert dash.status_code == 200
    assert "₽" not in dash.text
    assert "Стол офисный" in dash.text
    assert "Можно выпустить" in dash.text
    assert "7 шт" in dash.text  # до закупки максимум 7 (§13 шаг 2)
    assert 'href="/productions/new?specification_id=1"' in dash.text
    assert "Запустить производство" in dash.text
    assert "Новое" in dash.text and "Готово к производству" in dash.text


def test_sales_dashboard_no_cost(client, as_role):
    """FR-31: остатки ГП и последние отгрузки с выручкой; себестоимости нет."""
    _prepare_demo_day(client, as_role)
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "8", "price": "3500"}]},
    )
    client.post(f"/api/v1/shipments/{r.json()['id']}/post")

    dash = client.get("/")
    assert dash.status_code == 200
    assert "Быстрая отгрузка" in dash.text
    assert 'href="/shipments/new"' in dash.text
    assert "Остатки ГП" in dash.text
    assert "2 шт" in dash.text
    assert "Последние отгрузки" in dash.text
    assert "28 000,00 ₽" in dash.text
    assert "Себестоимость" not in dash.text
    assert "Маржа" not in dash.text
    assert "16 800" not in dash.text


def test_director_dashboard_kpi(client, as_role):
    """FR-32/§13 шаг 4: KPI, топ-товары/покупатели, селектор месяца, экспорт."""
    _prepare_demo_day(client, as_role)
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "8", "price": "3500"}]},
    )
    client.post(f"/api/v1/shipments/{r.json()['id']}/post")

    as_role("DIRECTOR")
    dash = client.get("/")
    assert dash.status_code == 200
    assert "2 200,00 ₽" in dash.text  # материалы
    assert "4 200,00 ₽" in dash.text  # ГП
    assert "28 000,00 ₽" in dash.text  # продажи за месяц
    assert "16 800,00 ₽" in dash.text  # себестоимость
    assert "11 200,00 ₽" in dash.text  # маржа
    assert "40,00" in dash.text  # маржинальность
    assert "Топ товары" in dash.text and "Топ покупатели" in dash.text
    assert "Стол офисный" in dash.text and "Офис-Стиль" in dash.text
    assert 'href="/api/v1/export/stock.csv"' in dash.text

    # селектор месяца: явный параметр ?month=YYYY-MM
    dash2 = client.get("/", params={"month": "2026-12"})
    assert dash2.status_code == 200
    assert "28 000,00 ₽" in dash2.text


def test_admin_dashboard_and_demo_reset(client, as_role):
    """§4.1/§13 шаг 9: админ видит дашборд руководителя и сбрасывает демо;
    продажнику сброс недоступен."""
    _prepare_demo_day(client, as_role)
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "8", "price": "3500"}]},
    )
    client.post(f"/api/v1/shipments/{r.json()['id']}/post")

    as_role("ADMIN")
    dash = client.get("/")
    assert dash.status_code == 200
    assert "2 200,00 ₽" in dash.text  # раздел руководителя
    assert "Сбросить демо" in dash.text
    assert 'action="/demo/reset-page"' in dash.text
    assert 'href="/api/v1/export/stock.csv"' in dash.text

    r2 = client.post(
        "/demo/reset-page",
        data={"csrf_token": _csrf(dash.text)},
        follow_redirects=True,
    )
    assert r2.status_code == 200
    assert "Демо сброшено" in r2.text
    assert _product_qty(client, "MAT-002") == "30"  # ножки вернулись
    assert _product_qty(client) == "0"  # ГП пуста

    # продажник: сброс недоступен (demo.reset только у админа)
    as_role("SALES")
    page = client.get("/")
    r3 = client.post(
        "/demo/reset-page", data={"csrf_token": _csrf(page.text)},
        follow_redirects=True,
    )
    assert "Недостаточно прав" in r3.text
    assert _product_qty(client) == "0"  # данные не тронуты (ГП продажнику видна)


# --- Админка: пользователи (FR-42) ----------------------------------------------------

def test_admin_users_block_and_unblock(client, as_role):
    """Блокировка продажника со страницы: switch роли отдает 422; разблокировка
    возвращает вход; свою учетную запись заблокировать нельзя."""
    as_role("ADMIN")
    page = client.get("/admin/users")
    assert page.status_code == 200
    assert "sales" in page.text and "Орлова Мария" in page.text
    assert "purchaser" in page.text

    sales_id = _user_id("sales")
    r = client.post(
        f"/admin/users/{sales_id}/update",
        data={"csrf_token": _csrf(page.text), "role": "SALES",
              "full_name": "Орлова Мария"},  # checkbox is_active не отмечен
        follow_redirects=False,
    )
    assert r.status_code == 303
    switch = client.post("/api/v1/auth/switch", json={"role": "SALES"})
    assert switch.status_code == 422  # активного пользователя роли нет

    # разблокировка возвращает вход
    page = client.get("/admin/users")
    r2 = client.post(
        f"/admin/users/{sales_id}/update",
        data={"csrf_token": _csrf(page.text), "role": "SALES",
              "full_name": "Орлова Мария", "is_active": "1"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    assert client.post("/api/v1/auth/switch", json={"role": "SALES"}).status_code == 200
    as_role("ADMIN")

    # самоблокировка запрещена
    admin_id = _user_id("admin")
    page = client.get("/admin/users")
    r3 = client.post(
        f"/admin/users/{admin_id}/update",
        data={"csrf_token": _csrf(page.text), "role": "ADMIN",
              "full_name": "Администратор"},
        follow_redirects=True,
    )
    assert "Нельзя блокировать свою учетную запись" in r3.text


def test_admin_users_page_forbidden_for_others(client, as_role):
    as_role("SALES")
    assert client.get("/admin/users", follow_redirects=False).status_code in (303, 403)


# --- Админка: аудит (FR-43, §13 шаг 6) -------------------------------------------------

def test_admin_audit_page_and_filters(client, as_role):
    """Журнал показывает LOGIN/DOC_CREATE/DOC_POST и ошибки; фильтры работают;
    руководителю детали скрыты."""
    purchaser_id = _user_id("purchaser")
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
    page = client.get("/admin/audit")
    assert page.status_code == 200
    assert "LOGIN" in page.text
    assert "DOC_CREATE" in page.text
    assert "DOC_POST" in page.text
    assert "DOC_POST_FAILED" in page.text
    assert "Ошибка" in page.text
    assert '"number"' in page.text  # детали видны только audit.view.all

    # фильтр по действию
    filtered = client.get("/admin/audit", params={"action": "DOC_POST"})
    body = filtered.text.split("<tbody", 1)[-1].split("</tbody>", 1)[0]
    assert "DOC_POST" in body
    assert "DOC_CREATE" not in body

    # фильтр по пользователю
    by_user = client.get("/admin/audit", params={"user_id": purchaser_id})
    body = by_user.text.split("<tbody", 1)[-1].split("</tbody>", 1)[0]
    assert "purchaser" in body
    assert "admin" not in body

    # руководитель: журнал виден, детали скрыты (§4.2 «П»)
    as_role("DIRECTOR")
    page = client.get("/admin/audit")
    assert page.status_code == 200
    assert "DOC_POST" in page.text
    assert '"number"' not in page.text


def test_admin_audit_forbidden_without_cap(client, as_role):
    as_role("SALES")
    assert client.get("/admin/audit", follow_redirects=False).status_code in (303, 403)
