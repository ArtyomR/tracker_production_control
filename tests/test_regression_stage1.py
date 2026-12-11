"""Регрессионные тесты по находкам код-ревью этапа 1."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

import app.db as app_db
from app.numbering import next_number
from app.types import DocType, ScaledInt
from app.warehouse.stock_engine import balances_match_movements


def test_scaled_int_roundtrip():
    """NIT#20: прямой тест TypeDecorator — 0, отрицательные, 2.5, HALF_UP."""
    t3 = ScaledInt(3)
    assert t3.process_bind_param(Decimal("2.5"), None) == 2500
    assert t3.process_bind_param(Decimal("0"), None) == 0
    assert t3.process_bind_param(Decimal("-30"), None) == -30000
    assert t3.process_bind_param("1.2345", None) == 1235  # HALF_UP по 3-му знаку
    assert t3.process_result_value(2500, None) == Decimal("2.500")
    m2 = ScaledInt(2)
    assert m2.process_bind_param(Decimal("11200"), None) == 1120000
    assert m2.process_result_value(1120000, None) == Decimal("11200.00")


def test_unpost_after_repost_single_reversal(client, as_role):
    """MAJOR#2: post → unpost → post → unpost: вторая отмена не удваивает реверсы."""
    as_role("PURCHASER")
    payload = {
        "supplier_id": 1,
        "warehouse_id": 1,
        "lines": [{"material_id": 2, "qty": "20", "price": "250"}],
    }
    doc_id = client.post("/api/v1/receipts", json=payload).json()["id"]
    assert client.post(f"/api/v1/receipts/{doc_id}/post").status_code == 200
    as_role("ADMIN")
    assert client.post(f"/api/v1/receipts/{doc_id}/unpost").status_code == 200
    as_role("PURCHASER")
    assert client.post(f"/api/v1/receipts/{doc_id}/post").status_code == 200
    as_role("ADMIN")
    r = client.post(f"/api/v1/receipts/{doc_id}/unpost")
    assert r.status_code == 200, r.text
    # ножек должно вернуться ровно 30 (не 10!)
    with app_db.SessionLocal() as s:
        from app.models import Nomenclature, StockBalance, Warehouse

        leg = s.scalars(select(Nomenclature).where(Nomenclature.sku == "MAT-002")).one()
        wh = s.scalars(select(Warehouse).where(Warehouse.name == "Склад материалов")).one()
        b = s.get(StockBalance, (wh.id, leg.id))
        assert b.qty == 30
        assert balances_match_movements(s) == []
        # движений REVERSAL — ровно 2 (по одной партии проведения)
        n = s.scalar(
            select(func.count()).select_from(
                __import__("app.models", fromlist=["StockMovement"]).StockMovement
            ).where(
                __import__("app.models", fromlist=["StockMovement"]).StockMovement.movement_type
                == "REVERSAL"
            )
        )
        assert n == 2


def test_task_number_continues_after_seed(client, as_role):
    """MAJOR#3: после seed следующий номер задания — T-0004, не T-0001."""
    with app_db.SessionLocal() as s:
        assert next_number(s, DocType.TASK) == "T-0004"
        assert next_number(s, DocType.TASK) == "T-0005"
        s.rollback()


def test_post_failure_is_audited(client, as_role):
    """AC-20/BR-20: ошибка проведения попадает в аудит."""
    as_role("PURCHASER")
    payload = {
        "supplier_id": 1,
        "warehouse_id": 1,
        "lines": [{"material_id": 1, "qty": "5", "price": "2"}],
    }
    doc_id = client.post("/api/v1/receipts", json=payload).json()["id"]
    client.post(f"/api/v1/receipts/{doc_id}/post")
    # повторное проведение → 409 + аудит
    r = client.post(f"/api/v1/receipts/{doc_id}/post")
    assert r.status_code == 409
    with app_db.SessionLocal() as s:
        from app.models import AuditLog

        rows = s.scalars(
            select(AuditLog).where(AuditLog.action == "DOC_POST_FAILED")
        ).all()
        assert len(rows) == 1
        assert rows[0].details["code"] == "DOC_STATUS"


def test_num_str_zero_negative():
    """NIT#16: Decimal('-0.000') не даёт «-0»."""
    from app.errors import num_str

    assert num_str(Decimal("-0.000")) == "0"
    assert num_str(Decimal("2.5")) == "2,5"


def test_ac12_unpost_receipt_after_consumption_409(client, as_role):
    """AC-12: поступление 20 ножек → выпуск 10 столов (списано 40 ножек) →
    админ отменяет поступление: 10 − 20 = −10 → 409 UNPOST_WOULD_NEGATIVE."""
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
    assert client.post(f"/api/v1/productions/{r.json()['id']}/post").status_code == 200
    # ножек осталось 10
    as_role("ADMIN")
    r = client.post(f"/api/v1/receipts/{receipt_id}/unpost")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "UNPOST_WOULD_NEGATIVE"
    assert "10 − 20 = -10" in err["message"]
    # остатки не изменились
    as_role("ADMIN")
    stock = {x["name"]: x for x in client.get("/api/v1/stock").json()["items"]}
    assert stock["Ножка"]["qty"] == "10"
