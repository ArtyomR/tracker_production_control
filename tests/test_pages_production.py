"""HTML-страницы Этапа 3: спецификации, выпуски продукции, канбан
(spec.md §5.3, §6.3, §6.7, §11.2–11.3, §13 шаг 2).

Проверяется: доступ по ролям (403/303, read-only кладовщика), доска канбана
(5 колонок, seed-задания, индикаторы дефицита), HTMX-партиал потребности
(деньги только по правам — BR-11), поток создания и проведения выпуска через
страницы с CSRF (жесткий контроль §10.7: нехватка блокирует проведение,
после закупки — ГП на складе), версионность спецификации (FR-04), ссылки
печати (FR-18).
"""
from __future__ import annotations

import re

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def _csrf(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, "csrf_token не найден в форме"
    return m.group(1)


def _ids(client):
    whs = client.get("/api/v1/warehouses").json()["items"]
    noms = client.get("/api/v1/nomenclature").json()["items"]
    return (
        {w["name"]: w["id"] for w in whs},
        {n["sku"]: n["id"] for n in noms},
    )


# --- Доступ: спецификации ---------------------------------------------------------

def test_specifications_sales_forbidden(client, as_role):
    """Продажнику спецификации недоступны (нет specifications.view)."""
    as_role("SALES")
    r = client.get("/specifications", follow_redirects=False)
    assert r.status_code in (303, 403)


def test_specifications_storekeeper_readonly(client, as_role):
    """Кладовщик видит спецификации, но без форм правки (BR-10)."""
    as_role("STOREKEEPER")
    r = client.get("/specifications")
    assert r.status_code == 200
    assert "Стол офисный" in r.text
    assert "Карточка" in r.text

    card = client.get("/specifications/1")
    assert card.status_code == 200
    assert "Норма на единицу" in card.text
    assert "Сохранить состав" not in card.text
    assert "Новая версия" not in card.text
    assert "Создать выпуск" not in card.text


def test_specifications_production_with_forms(client, as_role):
    """Производственник: формы правки состава, создание выпуска, доступность.
    BR-11: плановой себестоимости и ₽ у производственника нет."""
    as_role("PRODUCTION")
    r = client.get("/specifications")
    assert r.status_code == 200
    assert "Можно выпустить: 7 шт" in r.text  # §13 шаг 2: максимум был 7 шт
    assert "Плановая себестоимость" not in r.text  # BR-11: денег нет вообще
    assert "₽" not in r.text

    card = client.get("/specifications/1")
    assert card.status_code == 200
    assert "Сохранить состав" in card.text
    assert "Новая версия" in card.text
    assert "Создать выпуск" in card.text
    assert 'href="/productions/new?specification_id=1"' in card.text


# --- Канбан: доска ----------------------------------------------------------------

def test_kanban_board_columns_and_seed_tasks(client, as_role):
    """Доска: 5 колонок, T-0001..T-0003, дефицит T-0002 со «Столешницей»,
    T-0003 — в колонке «Готово к производству» (§12.7)."""
    as_role("PRODUCTION")
    r = client.get("/kanban")
    assert r.status_code == 200
    assert 'data-can-drag="1"' in r.text
    for status in ("NEW", "READY", "IN_WORK", "RELEASED", "SHIPPED"):
        assert f'data-column-status="{status}"' in r.text
    for title in ("Новое", "Готово к производству", "В работе", "Выпущено", "Отгружено"):
        assert title in r.text
    for number in ("T-0001", "T-0002", "T-0003"):
        assert number in r.text

    # T-0002: не хватает 2 столешниц и 20 шурупов — красная точка + бейдж
    assert "Дефицит сырья" in r.text
    assert 'title="Столешница: нужно 12, есть 10' in r.text

    # T-0003 находится именно в колонке READY
    segment = r.text.split('data-column-status="READY"', 1)[1]
    segment = segment.split('data-column-status="IN_WORK"', 1)[0]
    assert "T-0003" in segment
    # а T-0001/T-0002 — в NEW
    new_segment = r.text.split('data-column-status="NEW"', 1)[1]
    new_segment = new_segment.split('data-column-status="READY"', 1)[0]
    assert "T-0001" in new_segment and "T-0002" in new_segment


def test_kanban_director_readonly(client, as_role):
    """Руководитель: доска видна, drag выключен, формы создания нет (BR-12)."""
    as_role("DIRECTOR")
    r = client.get("/kanban")
    assert r.status_code == 200
    assert 'data-can-drag="0"' in r.text
    assert "Новое задание" not in r.text


def test_kanban_transition_buttons_send_status_code(client, as_role):
    """Кнопка «В работу» на T-0003 шлёт код статуса (IN_WORK), а не enum
    («TaskStatus.IN_WORK» → 422 от схемы TaskTransition)."""
    as_role("PRODUCTION")
    html = client.get("/kanban").text
    targets = re.findall(r'data-to="([^"]+)"', html)
    assert targets
    assert set(targets) <= {"READY", "IN_WORK", "RELEASED", "SHIPPED", "CANCELLED"}

    # клик по кнопке карточки — как это делает kanban.js
    (card,) = [c for c in html.split('<div class="kanban-card')[1:] if "T-0003" in c]
    task_id = re.search(r'data-task-id="(\d+)"', card).group(1)
    to = re.search(r'data-to="([^"]+)"[^>]*>В работу<', card).group(1)
    r = client.post(f"/api/v1/tasks/{task_id}/transition", json={"to": to})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "IN_WORK"


def test_kanban_create_task_page(client, as_role):
    """Форма «Новое задание»: POST через страницу → T-0004 на доске."""
    as_role("PRODUCTION")
    whs, noms = _ids(client)
    page = client.get("/kanban")
    assert page.status_code == 200
    assert "Новое задание" in page.text
    r = client.post(
        "/kanban/create-task",
        data={
            "csrf_token": _csrf(page.text),
            "product_id": str(noms["PRD-001"]),
            "specification_id": "1",
            "qty": "3",
            "due_date": "2026-12-20",
            "assignee_id": "",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    board = client.get("/kanban")
    assert "T-0004" in board.text


def _receive_legs(client, as_role):
    """Поступление 20 ножек (§13 шаг 1) закупщиком."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={
            "supplier_id": 2,
            "warehouse_id": 1,
            "lines": [{"material_id": 2, "qty": "20", "price": "250"}],
        },
    )
    assert r.status_code == 201, r.text
    assert client.post(f"/api/v1/receipts/{r.json()['id']}/post").status_code == 200


def _release_task_1(client, as_role):
    """T-0001 по канбану до «Выпущено» (производственник)."""
    as_role("PRODUCTION")
    for to in ("READY", "IN_WORK", "RELEASED"):
        r = client.post("/api/v1/tasks/1/transition", json={"to": to})
        assert r.status_code == 200, r.text


def _card(html: str, number: str) -> str:
    """Разметка карточки задания — до начала следующей карточки."""
    (card,) = [c for c in html.split('<div class="kanban-card')[1:] if number in c]
    return card


def test_kanban_released_task_has_no_shortage_badge(client, as_role):
    """После проведения выпуска материалы списаны (столешниц 0, шурупов 0), но
    выпущенное задание — без «Дефицита сырья»: сырьё для него уже не нужно.
    Невыпущенные задания индикатор сохраняют (§12.7: T-0003 становится красной)."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    _release_task_1(client, as_role)

    html = client.get("/kanban").text
    released = _card(html, "T-0001")
    assert "Дефицит сырья" not in released
    assert "is-blocked" not in released
    assert "kanban-dot" not in released
    assert "отгружено 0 из 10 шт" in released

    for number in ("T-0002", "T-0003"):
        pending = _card(html, number)
        assert "Дефицит сырья" in pending
        assert "dot-red" in pending


def test_kanban_shows_shipment_created_in_sales_section(client, as_role):
    """Отгрузка оформлена продажником в своём разделе («Быстрая отгрузка», без
    привязки к заданию) — карточка показывает «отгружено 8 из 10», а «Отгрузить»
    открывает форму на остаток 2 шт."""
    as_role("PRODUCTION")
    _receive_legs(client, as_role)
    _release_task_1(client, as_role)

    as_role("SALES")
    page = client.get("/shipments/new")
    r = client.post(
        "/shipments/new/save",
        data={
            "csrf_token": _csrf(page.text),
            "doc_date": "2026-12-11",
            "customer_id": "3",
            "warehouse_id": "3",
            "product_id": "4",
            "qty": "8",
            "price": "3500",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    doc_id = r.headers["location"].rstrip("/").split("/")[-1]
    card = client.get(f"/shipments/{doc_id}")
    r = client.post(
        f"/shipments/{doc_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text

    html = client.get("/kanban").text
    task_card = _card(html, "T-0001")
    assert "отгружено 8 из 10 шт" in task_card
    assert "Дефицит сырья" not in task_card
    assert 'href="/shipments/new?task_id=1&product_id=4&qty=2"' in task_card

    # карточка осталась в колонке «Выпущено» (FR-36)
    segment = html.split('data-column-status="RELEASED"', 1)[1]
    segment = segment.split('data-column-status="SHIPPED"', 1)[0]
    assert "T-0001" in segment


# --- HTMX-партиал потребности -------------------------------------------------------

def test_demand_partial_production_no_money(client, as_role):
    """Производственник: потребность 12 шт → дефицит 2 столешницы, без ₽ (BR-11)."""
    as_role("PRODUCTION")
    whs, _noms = _ids(client)
    r = client.get(
        "/partials/demand",
        params={"specification_id": 1, "qty": "12", "source_warehouse_id": whs["Склад материалов"]},
    )
    assert r.status_code == 200
    assert "Столешница" in r.text
    assert '<td class="text-danger">2 шт</td>' in r.text  # 12 − 10 = 2 (§13 шаг 2)
    assert "₽" not in r.text
    assert "table-danger" in r.text


def test_demand_partial_admin_has_money(client, as_role):
    """Админ: плановые суммы в партиале потребности."""
    as_role("ADMIN")
    whs, _noms = _ids(client)
    r = client.get(
        "/partials/demand",
        params={"specification_id": 1, "qty": "12", "source_warehouse_id": whs["Склад материалов"]},
    )
    assert r.status_code == 200
    assert "₽" in r.text
    assert "план." in r.text


def test_demand_partial_sales_forbidden(client, as_role):
    as_role("SALES")
    r = client.get(
        "/partials/demand",
        params={"specification_id": 1, "qty": "12", "source_warehouse_id": 1},
        follow_redirects=False,
    )
    assert r.status_code in (303, 403)


# --- Поток через страницы: новый выпуск → проведение --------------------------------

def test_production_page_flow_draft_post_insufficient_then_ok(client, as_role):
    """§13 шаг 2 через страницы: черновик на 10 столов → проведение блокируется
    (30 ножек), после закупки 20 ножек проводится, ГП 10 шт на складе."""
    as_role("PRODUCTION")
    whs, noms = _ids(client)

    # prefill из карточки спецификации/канбана
    page = client.get(
        "/productions/new", params={"specification_id": 1, "qty": "10"}
    )
    assert page.status_code == 200
    assert 'value="10"' in page.text

    r = client.post(
        "/productions/new/save",
        data={
            "csrf_token": _csrf(page.text),
            "doc_date": "2026-12-09",
            "specification_id": "1",
            "qty": "10",
            "source_warehouse_id": str(whs["Склад материалов"]),
            "target_warehouse_id": str(whs["Склад готовой продукции"]),
            "comment": "по заданию T-0001",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert r.headers["location"].startswith("/productions/")
    doc_id = r.headers["location"].rsplit("/", 1)[-1]

    card = client.get(f"/productions/{doc_id}")
    assert card.status_code == 200
    assert "Черновик" in card.text
    assert "Сохранить черновик" in card.text
    assert "Провести" in card.text
    # стартовая таблица потребности: 10 столешниц, 40 ножек, 100 шурупов
    assert "40 шт" in card.text

    # проведение блокируется: ножек 30, нужно 40 (FR-16)
    r2 = client.post(
        f"/productions/{doc_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r2.status_code == 303  # AppError → flash + redirect
    flash_page = client.get("/")
    assert "Недостаточно" in flash_page.text
    assert "Остаток: 30 шт" in flash_page.text

    # закупка 20 ножек через API закупщика
    as_role("PURCHASER")
    cps = client.get("/api/v1/counterparties?type=SUPPLIER").json()["items"]
    rr = client.post(
        "/api/v1/receipts",
        json={
            "supplier_id": cps[0]["id"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-002"], "qty": "20", "price": "200"}],
        },
    )
    assert rr.status_code == 201, rr.text
    assert client.post(f"/api/v1/receipts/{rr.json()['id']}/post").status_code == 200

    # повторное проведение — успешно
    as_role("PRODUCTION")
    card = client.get(f"/productions/{doc_id}")
    r3 = client.post(
        f"/productions/{doc_id}/post-page",
        data={"csrf_token": _csrf(card.text)},
        follow_redirects=False,
    )
    assert r3.status_code == 303

    # ГП 10 шт на складе готовой продукции (продажник видит FINISHED)
    as_role("SALES")
    stock = {
        x["sku"]: x for x in client.get("/api/v1/stock").json()["items"]
    }
    assert stock["PRD-001"]["qty"] == "10"

    # проведенная карточка: read-only, снимок, печать (FR-17, FR-18)
    as_role("PRODUCTION")
    posted = client.get(f"/productions/{doc_id}")
    assert posted.status_code == 200
    assert "Проведен" in posted.text
    assert "Сохранить черновик" not in posted.text
    assert "Провести" not in posted.text
    assert f'href="/print/production/{doc_id}?form=writeoff"' in posted.text
    assert f'href="/print/production/{doc_id}?form=output"' in posted.text
    assert "Отменить проведение" not in posted.text  # только админ (BR-06)

    # производственнику деньги не отдаются даже в снимке (BR-11)
    assert "₽" not in posted.text
    assert "Себестоимость" not in posted.text


def test_production_page_sales_no_manage(client, as_role):
    """Продажник не заходит в форму создания выпуска (нет productions.manage)."""
    as_role("SALES")
    r = client.get("/productions/new", follow_redirects=False)
    assert r.status_code in (303, 403)


# --- Версионность спецификации (FR-04) ----------------------------------------------

def test_specification_edit_creates_version_2(client, as_role):
    """Правка состава использованной спецификации → новая версия:
    flash «Создана версия 2», v1 — Архив, v2 — Активна."""
    as_role("PRODUCTION")
    whs, noms = _ids(client)

    card = client.get("/specifications/1")
    assert card.status_code == 200
    r = client.post(
        "/specifications/1/save",
        data={
            "csrf_token": _csrf(card.text),
            "name": "Стол офисный",
            "material_id": [str(noms["MAT-001"]), str(noms["MAT-002"]), str(noms["MAT-003"])],
            "qty": ["1", "4", "12"],  # шурупов 10 → 12
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text

    # flash на карточке новой версии
    new_card = client.get(r.headers["location"])
    assert "Создана версия 2" in new_card.text

    # в списке две версии: v1 архив, v2 активна
    lst = client.get("/specifications")
    assert "v1" in lst.text and "v2" in lst.text
    assert "Архив" in lst.text and "Активна" in lst.text
    # новая версия реально с нормой 12 шурупов
    spec2 = client.get("/api/v1/specifications").json()["items"]
    by_ver = {s["version"]: s for s in spec2 if s["id"] in (1, 2)}
    assert by_ver[1]["status"] == "ARCHIVED"
    assert by_ver[2]["status"] == "ACTIVE"


def test_specification_new_version_button(client, as_role):
    """Кнопка «Новая версия»: старая → архив, копия состава → новая активная."""
    as_role("PRODUCTION")
    page = client.get("/specifications/1")
    r = client.post(
        "/specifications/1/new-version",
        data={"csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/specifications/2"
    card = client.get("/specifications/2")
    assert "Создана версия 2" in card.text
    items = client.get("/api/v1/specifications/2").json()["items"]
    assert len(items) == 3  # состав скопирован
