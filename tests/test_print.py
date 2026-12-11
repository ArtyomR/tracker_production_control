"""Печатные формы (spec.md AC-18, FR-39..FR-41)."""
from __future__ import annotations


def _run_demo_flow(client, as_role):
    """§13: закупка 20 ножек → выпуск 10 столов → отгрузка 8 шт. Возвращает id документов."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "20", "price": "250"}]},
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
    client.post(f"/api/v1/productions/{prod_id}/post")
    as_role("SALES")
    r = client.post(
        "/api/v1/shipments",
        json={"customer_id": 3, "warehouse_id": 3,
              "lines": [{"product_id": 4, "qty": "8", "price": "3500"}]},
    )
    ship_id = r.json()["id"]
    client.post(f"/api/v1/shipments/{ship_id}/post")
    return receipt_id, prod_id, ship_id


def test_ac18_receipt_print_forms(client, as_role):
    """AC-18: приходный ордер и накладная содержат номер, дату, контрагента, строки, итоги."""
    receipt_id, _, _ = _run_demo_flow(client, as_role)
    as_role("ADMIN")
    r = client.get(f"/print/receipt/{receipt_id}?form=order")
    assert r.status_code == 200
    html = r.text
    assert "Приходный ордер" in html
    assert "ООО «Фурнитура»" in html
    assert "Ножка" in html and "MAT-002" in html
    assert "5 000,00 ₽" in html  # итог с разделителями
    assert "Сдал (поставщик)" in html and "Принял (кладовщик)" in html
    assert "Иванов Пётр" not in html  # подписи — из настроек организации
    r = client.get(f"/print/receipt/{receipt_id}?form=invoice")
    assert r.status_code == 200
    assert "Товарная накладная" in r.text


def test_ac18_production_print_forms(client, as_role):
    """AC-18: акт списания и акт выпуска; производственнику — без денег (BR-11)."""
    _, prod_id, _ = _run_demo_flow(client, as_role)
    as_role("PRODUCTION")
    r = client.get(f"/print/production/{prod_id}?form=writeoff")
    assert r.status_code == 200
    html = r.text
    assert "Акт списания материалов" in html
    assert "Ножка" in html and "40" in html
    assert "₽" not in html  # BR-11: печатная форма производственника без сумм
    assert "Материальные затраты" not in html
    r = client.get(f"/print/production/{prod_id}?form=output")
    assert r.status_code == 200
    assert "Акт выпуска готовой продукции" in r.text
    assert "₽" not in r.text
    # администратор видит суммы
    as_role("ADMIN")
    html = client.get(f"/print/production/{prod_id}?form=writeoff").text
    assert "Материальные затраты" in html
    assert "21 000,00 ₽" in html
    assert "220,0000" in html  # средняя 4 знака


def test_ac18_shipment_print_forms(client, as_role):
    """AC-18: ТОРГ-12 и расходный ордер; кладовщику ТОРГ-12 недоступна (§4.3)."""
    _, _, ship_id = _run_demo_flow(client, as_role)
    as_role("SALES")
    r = client.get(f"/print/shipment/{ship_id}?form=torg12")
    assert r.status_code == 200
    html = r.text
    assert "ТОРГ-12" in html
    assert "ООО «Офис-Стиль»" in html
    assert "28 000,00 ₽" in html
    assert "16 800" not in html  # себестоимости в форме отгрузки нет в принципе
    r = client.get(f"/print/shipment/{ship_id}?form=order")
    assert "Расходный ордер" in r.text
    assert "28 000,00 ₽" in r.text

    as_role("STOREKEEPER")
    assert client.get(f"/print/shipment/{ship_id}?form=torg12").status_code == 403
    r = client.get(f"/print/shipment/{ship_id}?form=order")
    assert r.status_code == 200
    assert "₽" not in r.text  # расходный ордер кладовщика без сумм

    as_role("PRODUCTION")
    assert client.get(f"/print/shipment/{ship_id}?form=order").status_code == 403
    as_role("PURCHASER")
    # закупщику недоступны печать отгрузки (нет права print.shipment)
    assert client.get(f"/print/shipment/{ship_id}?form=order").status_code == 403


def test_print_draft_preview(client, as_role):
    """Черновик печатается с пометкой ЧЕРНОВИК (превью)."""
    as_role("PURCHASER")
    r = client.post(
        "/api/v1/receipts",
        json={"supplier_id": 2, "warehouse_id": 1,
              "lines": [{"material_id": 2, "qty": "1", "price": "100"}]},
    )
    receipt_id = r.json()["id"]
    as_role("ADMIN")
    html = client.get(f"/print/receipt/{receipt_id}?form=order").text
    assert "ЧЕРНОВИК" in html


def test_print_director_can_view(client, as_role):
    receipt_id, prod_id, ship_id = _run_demo_flow(client, as_role)
    as_role("DIRECTOR")
    assert client.get(f"/print/receipt/{receipt_id}?form=order").status_code == 200
    assert client.get(f"/print/production/{prod_id}?form=output").status_code == 200
    assert client.get(f"/print/shipment/{ship_id}?form=torg12").status_code == 200
