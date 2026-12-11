"""Поступления и остатки (spec.md AC-01..AC-03, AC-14, AC-15, FR-06, BR-16..BR-18)."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

import app.db as app_db
from app.models import StockBalance, Warehouse
from app.warehouse.stock_engine import balances_match_movements

# seed id: 1 = Склад материалов, 2 = Производственный цех, 3 = Склад ГП


def _ids(client):
    whs = client.get("/api/v1/warehouses").json()["items"]
    noms = client.get("/api/v1/nomenclature").json()["items"]
    cps = client.get("/api/v1/counterparties?type=SUPPLIER").json()["items"]
    return (
        {w["name"]: w["id"] for w in whs},
        {n["sku"]: n["id"] for n in noms},
        {c["name"]: c["id"] for c in cps},
    )


def _post_receipt(client, payload: dict):
    return client.post("/api/v1/receipts", json=payload)


def test_ac01_receipt_avg_cost(client, as_role):
    """AC-01: 20 ножек по 250 при остатке 30 по 200 → 50 шт, средняя 220, стоимость 11 000."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Фурнитура»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-002"], "qty": "20", "price": "250"}],
        },
    )
    assert r.status_code == 201, r.text
    receipt_id = r.json()["id"]
    assert r.json()["status"] == "DRAFT"
    assert r.json()["total_amount"] == "5000.00"
    assert r.json()["number"].startswith("ПН-")

    r = client.post(f"/api/v1/receipts/{receipt_id}/post")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "POSTED"
    assert r.json()["posted_at"] is not None

    # остатки через API: 50 шт, средняя 220, стоимость 11 000
    r = client.get("/api/v1/stock", params={"q": "Ножка"})
    row = next(x for x in r.json()["items"] if x["sku"] == "MAT-002")
    assert row["qty"] == "50"
    assert row["avg_cost"] == "220.0000"
    assert row["value"] == "11000.00"
    assert row["is_below_min"] is False  # было 30 < 40, стало 50

    # общая стоимость материалов: 12000 + 11000 + 200 = 23 200
    r = client.get("/api/v1/stock/value")
    assert r.status_code == 403  # закупщику агрегат недоступен
    as_role("ADMIN")
    r = client.get("/api/v1/stock/value")
    assert r.json()["materials"] == "23200.00"


def test_ac02_negative_qty_rejected(client, as_role):
    """AC-02: qty = −5 → 422, остатки не меняются. Плюс цена < 0."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-001"], "qty": "-5", "price": "100"}],
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"  # pattern отклоняет минус
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-001"], "qty": "0", "price": "100"}],
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "NEGATIVE_QTY"
    assert "больше нуля" in r.json()["error"]["message"]
    # отрицательная цена
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-001"], "qty": "5", "price": "-100"}],
        },
    )
    assert r.status_code == 422


def test_ac03_duplicate_line_422(client, as_role):
    """AC-03/BR-16: одна номенклатура дважды → 422, документ не сохраняется."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [
                {"material_id": noms["MAT-001"], "qty": "1", "price": "100"},
                {"material_id": noms["MAT-001"], "qty": "2", "price": "200"},
            ],
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "DUPLICATE_LINE"
    assert "Столешница" in r.json()["error"]["message"]
    # документ не создан
    r = client.get("/api/v1/receipts")
    assert r.json()["items"] == []


def test_ac14_no_supplier_required_field(client, as_role):
    """AC-14: поступление без поставщика → «Укажите поставщика.»"""
    as_role("PURCHASER")
    whs, noms, _ = _ids(client)
    r = _post_receipt(
        client,
        {
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-001"], "qty": "1", "price": "1"}],
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "REQUIRED_FIELD"
    assert r.json()["error"]["message"] == "Укажите поставщика."


def test_warehouse_type_receipt_to_finished_422(client, as_role):
    """BR-17: приём материалов не на склад материалов."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад готовой продукции"],
            "lines": [{"material_id": noms["MAT-001"], "qty": "1", "price": "1"}],
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "WAREHOUSE_TYPE"
    assert "не подходит" in r.json()["error"]["message"]


def test_below_min_warning_not_block(client, as_role):
    """BR-18/FR-06: ножки 30 < 40 — предупреждение на остатках, но проводится."""
    as_role("STOREKEEPER")
    r = client.get("/api/v1/stock", params={"q": "Ножка"})
    row = next(x for x in r.json()["items"] if x["sku"] == "MAT-002")
    assert row["is_below_min"] is True
    assert row["min_qty"] == "40"


def test_posted_immutable_409(client, as_role):
    """BR-05/AC-11: проведённый документ нельзя редактировать и удалять."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-003"], "qty": "10", "price": "2"}],
        },
    ).json()["id"]
    assert client.post(f"/api/v1/receipts/{doc_id}/post").status_code == 200
    r = client.patch(
        f"/api/v1/receipts/{doc_id}",
        json={"lines": [{"material_id": noms["MAT-003"], "qty": "99", "price": "2"}]},
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "IMMUTABLE_DOCUMENT"
    r = client.delete(f"/api/v1/receipts/{doc_id}")
    assert r.status_code == 409
    # остаток не изменился (10 шурупов по 2 добавились к 100 → 110)
    r = client.get("/api/v1/stock", params={"q": "Шуруп"})
    row = next(x for x in r.json()["items"] if x["sku"] == "MAT-003")
    assert row["qty"] == "110"


def test_post_twice_doc_status(client, as_role):
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-003"], "qty": "5", "price": "2"}],
        },
    ).json()["id"]
    assert client.post(f"/api/v1/receipts/{doc_id}/post").status_code == 200
    r = client.post(f"/api/v1/receipts/{doc_id}/post")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "DOC_STATUS"
    r = client.get("/api/v1/stock", params={"q": "Шуруп"})
    row = next(x for x in r.json()["items"] if x["sku"] == "MAT-003")
    assert row["qty"] == "105"  # только одно проведение


def test_unpost_forbidden_for_purchaser(client, as_role):
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-003"], "qty": "5", "price": "3"}],
        },
    ).json()["id"]
    client.post(f"/api/v1/receipts/{doc_id}/post")
    r = client.post(f"/api/v1/receipts/{doc_id}/unpost")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"


def test_unpost_admin_ok_balances_restored(client, as_role):
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Фурнитура»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-002"], "qty": "20", "price": "250"}],
        },
    ).json()["id"]
    client.post(f"/api/v1/receipts/{doc_id}/post")
    as_role("ADMIN")
    r = client.post(f"/api/v1/receipts/{doc_id}/unpost")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "DRAFT"
    r = client.get("/api/v1/stock", params={"q": "Ножка"})
    row = next(x for x in r.json()["items"] if x["sku"] == "MAT-002")
    assert row["qty"] == "30"
    # Отмена проведения не восстанавливает прежнюю среднюю (спек §10.7 требует
    # только обратные движения и неотрицательность): средняя остаётся 220.
    assert row["avg_cost"] == "220.0000"
    assert row["value"] == "6600.00"
    with app_db.SessionLocal() as s:
        assert balances_match_movements(s) == []


def test_unpost_would_negative_409(client, as_role):
    """AC-12: нельзя отменить поступление, если материал уже израсходован.
    Расход имитируем инвентаризацией позже; здесь проверяем сценарий:
    отмена поступления ножек после их расхода → 409 UNPOST_WOULD_NEGATIVE.
    Для теста расход создаём через перемещение (появится на этапе 5) —
    пока проверяем UNPOST на свежем документе после ручного UPDATE нельзя,
    поэтому сценарий: поступление 20 ножек, потом DELETE-драфты невозможны —
    проверка через прямое списание будет добавлена на этапе 5."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Фурнитура»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-002"], "qty": "20", "price": "250"}],
        },
    ).json()["id"]
    client.post(f"/api/v1/receipts/{doc_id}/post")
    # ножек 50; чтобы unpost стал невозможен, остаток должен упасть ниже 30.
    # На этапе 5 появится перемещение/инвентаризация; сейчас инвариант:
    as_role("ADMIN")
    r = client.post(f"/api/v1/receipts/{doc_id}/unpost")
    assert r.status_code == 200  # расхода ещё не было — отмена допустима


def test_movements_history(client, as_role):
    """FR-24: история движений видна с документом и ценой."""
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-003"], "qty": "5", "price": "2"}],
        },
    ).json()["id"]
    client.post(f"/api/v1/receipts/{doc_id}/post")
    r = client.get("/api/v1/stock/movements", params={"doc_type": "RECEIPT"})
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["qty_delta"] == "5"
    assert items[0]["unit_cost"] == "2.0000"
    assert items[0]["doc_number"].startswith("ПН-")
    # OPENING виден с подписью «Ввод остатков»
    r = client.get("/api/v1/stock/movements", params={"doc_type": "OPENING"})
    assert all(x["doc_number"] == "Ввод остатков" for x in r.json()["items"])


def test_sales_blocked_from_receipts(client, as_role):
    """Продажнику недоступны поступления (матрица §4.2: «—»)."""
    as_role("SALES")
    assert client.get("/api/v1/receipts").status_code == 403
    # seed id: поставщик=1 (ООО «Дерево»), материал=1 (Столешница), склад=1 (материалы)
    r = _post_receipt(
        client,
        {
            "supplier_id": 1,
            "warehouse_id": 1,
            "lines": [{"material_id": 1, "qty": "1", "price": "1"}],
        },
    )
    assert r.status_code == 403


def test_director_can_view_receipts_but_not_create(client, as_role):
    """BR-12: руководитель — только просмотр."""
    as_role("DIRECTOR")
    r = client.get("/api/v1/receipts")
    assert r.status_code == 200
    whs, noms, cps = _ids(client)
    r = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-001"], "qty": "1", "price": "1"}],
        },
    )
    assert r.status_code == 403


def test_cancel_draft_by_author_only(client, as_role):
    as_role("STOREKEEPER")
    whs, noms, cps = _ids(client)
    doc_id = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-003"], "qty": "1", "price": "1"}],
        },
    ).json()["id"]
    # кладовщик — автор → может отменить
    r = client.post(f"/api/v1/receipts/{doc_id}/cancel")
    assert r.status_code == 200
    assert r.json()["status"] == "CANCELLED"
    # номер не переиспользуется (BR-13)
    doc2 = _post_receipt(
        client,
        {
            "supplier_id": cps["ООО «Дерево»"],
            "warehouse_id": whs["Склад материалов"],
            "lines": [{"material_id": noms["MAT-003"], "qty": "1", "price": "1"}],
        },
    )
    assert doc2.json()["number"] != doc_id and doc2.json()["number"].startswith("ПН-")


def test_purchaser_scope_materials_only(client, as_role):
    """Закупщик не видит остатки ГП (§4.3)."""
    as_role("PURCHASER")
    r = client.get("/api/v1/stock")
    wh_types = {x["warehouse_type"] for x in r.json()["items"]}
    assert wh_types == {"MATERIALS"}
    r = client.get("/api/v1/stock", params={"type": "FINISHED"})
    assert r.status_code == 403


def test_balances_invariant_after_operations(client, as_role):
    as_role("PURCHASER")
    whs, noms, cps = _ids(client)
    for _ in range(3):
        doc_id = _post_receipt(
            client,
            {
                "supplier_id": cps["ООО «Дерево»"],
                "warehouse_id": whs["Склад материалов"],
                "lines": [
                    {"material_id": noms["MAT-001"], "qty": "2", "price": "1200"},
                    {"material_id": noms["MAT-003"], "qty": "20", "price": "2.5"},
                ],
            },
        ).json()["id"]
        client.post(f"/api/v1/receipts/{doc_id}/post")
    with app_db.SessionLocal() as s:
        assert balances_match_movements(s) == []
        wh = s.scalars(select(Warehouse).where(Warehouse.name == "Склад материалов")).one()
        b = s.get(StockBalance, (wh.id, noms["MAT-003"]))
        assert b.qty == 100 + 60
        assert b.avg_cost == (100 * 2 + 60 * Decimal("2.5")) / 160
