"""Сервис поступлений (spec.md FR-08..FR-12, BR-01..BR-05, BR-13, BR-16, BR-17)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..auth.permissions import can_see_field
from ..errors import (
    concurrent_update,
    duplicate_line,
    forbidden,
    negative_qty,
    not_found,
    required_field,
    unpost_would_negative,
    validation,
    warehouse_type,
)
from ..models import (
    Counterparty,
    Nomenclature,
    Receipt,
    ReceiptLine,
    User,
    Warehouse,
)
from ..numbering import next_number
from ..posting import ensure_draft, ensure_editable, mark_posted, mark_unposted, require_posted
from ..serialize import dec_money, dec_qty
from ..types import (
    DOC_STATUS_RU,
    DocStatus,
    DocType,
    MovementType,
    NomenclatureType,
    WarehouseType,
    utcnow,
)
from ..warehouse.stock_engine import MovementDraft, apply_movements, reverse_movements

MONEY_QUANT = Decimal("0.01")


def _parse_qty(value: str) -> Decimal:
    d = Decimal(value)
    if d <= 0:
        raise negative_qty()
    return d


def _parse_price(value: str) -> Decimal:
    d = Decimal(value)
    if d < 0:
        raise validation("Закупочная цена не может быть отрицательной.")
    return d


def validate_receipt_data(
    db: Session,
    *,
    supplier_id: int | None,
    warehouse_id: int | None,
    lines: Sequence[dict],
) -> None:
    """BR-03/BR-04/BR-10/BR-16/BR-17: поля, количества, цены, дубли, типы складов."""
    if not supplier_id:
        raise required_field("поставщика")
    supplier = db.get(Counterparty, supplier_id)
    if supplier is None or not supplier.is_supplier:
        raise required_field("поставщика")
    if not warehouse_id:
        raise required_field("склад")
    wh = db.get(Warehouse, warehouse_id)
    if wh is None:
        raise required_field("склад")
    if wh.type != WarehouseType.MATERIALS.value:
        raise warehouse_type(wh.name)
    if not lines:
        raise required_field("строку табличной части")
    seen: set[int] = set()
    for line in lines:
        nom = db.get(Nomenclature, line["material_id"])
        if nom is None:
            raise not_found("Номенклатура")
        if nom.type != NomenclatureType.MATERIAL.value:
            raise validation(f"«{nom.name}» не является материалом.")
        if nom.id in seen:
            raise duplicate_line(nom.name)
        seen.add(nom.id)


def _lines_from_payload(db: Session, payload_lines) -> list[dict]:
    return [
        {
            "material_id": l.material_id,
            "qty": _parse_qty(l.qty),
            "price": _parse_price(l.price),
        }
        for l in payload_lines
    ]


def create_receipt(db: Session, data, *, user: User) -> Receipt:
    lines = _lines_from_payload(db, data.lines)
    validate_receipt_data(
        db, supplier_id=data.supplier_id, warehouse_id=data.warehouse_id, lines=lines
    )
    doc = Receipt(
        number=next_number(db, DocType.RECEIPT),
        doc_date=data.doc_date or date.today(),
        supplier_id=data.supplier_id,
        warehouse_id=data.warehouse_id,
        status=DocStatus.DRAFT.value,
        total_amount=0,
        comment=data.comment,
        created_by=user.id,
        created_at=utcnow(),
        version=1,
    )
    db.add(doc)
    db.flush()
    for line in lines:
        db.add(
            ReceiptLine(
                receipt_id=doc.id,
                material_id=line["material_id"],
                qty=line["qty"],
                price=line["price"],
                amount=(line["qty"] * line["price"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            )
        )
    _recalc_total(db, doc)
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_CREATE", entity_type="receipt",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def _recalc_total(db: Session, doc: Receipt) -> None:
    total = Decimal(0)
    for line in db.scalars(select(ReceiptLine).where(ReceiptLine.receipt_id == doc.id)):
        total += line.amount
    doc.total_amount = total.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def update_receipt(db: Session, receipt_id: int, data, *, user: User) -> Receipt:
    doc = db.get(Receipt, receipt_id)
    if doc is None:
        raise not_found("Поступление")
    ensure_editable(doc)
    if data.version is not None and data.version != doc.version:
        raise concurrent_update()
    if data.doc_date is not None:
        doc.doc_date = data.doc_date
    supplier_id = data.supplier_id if data.supplier_id is not None else doc.supplier_id
    warehouse_id = data.warehouse_id if data.warehouse_id is not None else doc.warehouse_id
    lines = _lines_from_payload(db, data.lines) if data.lines is not None else [
        {"material_id": l.material_id, "qty": l.qty, "price": l.price}
        for l in db.scalars(select(ReceiptLine).where(ReceiptLine.receipt_id == doc.id))
    ]
    validate_receipt_data(db, supplier_id=supplier_id, warehouse_id=warehouse_id, lines=lines)
    doc.supplier_id = supplier_id
    doc.warehouse_id = warehouse_id
    if data.comment is not None:
        doc.comment = data.comment
    # строки пересоздаются (черновик, BR-05: проведённый сюда не попадает)
    for old in db.scalars(select(ReceiptLine).where(ReceiptLine.receipt_id == doc.id)):
        db.delete(old)
    db.flush()
    for line in lines:
        db.add(
            ReceiptLine(
                receipt_id=doc.id,
                material_id=line["material_id"],
                qty=line["qty"],
                price=line["price"],
                amount=(line["qty"] * line["price"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            )
        )
    _recalc_total(db, doc)
    doc.version += 1
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_UPDATE", entity_type="receipt",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def post_receipt(db: Session, receipt_id: int, *, user: User) -> Receipt:
    """Проведение (FR-09, §10.7): приход материалов + пересчёт средней."""
    doc = db.get(Receipt, receipt_id)
    if doc is None:
        raise not_found("Поступление")
    ensure_draft(doc)
    lines = db.scalars(select(ReceiptLine).where(ReceiptLine.receipt_id == doc.id)).all()
    validate_receipt_data(
        db,
        supplier_id=doc.supplier_id,
        warehouse_id=doc.warehouse_id,
        lines=[{"material_id": l.material_id, "qty": l.qty, "price": l.price} for l in lines],
    )
    drafts = [
        MovementDraft(
            warehouse_id=doc.warehouse_id,
            nomenclature_id=l.material_id,
            qty_delta=l.qty,
            movement_type=MovementType.RECEIPT,
            unit_cost=l.price,
            doc_line_id=l.id,
        )
        for l in lines
    ]
    apply_movements(
        db, doc_type=DocType.RECEIPT, doc_id=doc.id, created_by=user.id, drafts=drafts
    )
    mark_posted(doc)
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_POST", entity_type="receipt",
        entity_id=doc.id, details={"number": doc.number, "total": dec_money(doc.total_amount)},
    )
    return doc


def unpost_receipt(db: Session, receipt_id: int, *, user: User) -> Receipt:
    """Отмена проведения: обратные движения; отказ при отрицательном остатке (BR-07)."""
    doc = db.get(Receipt, receipt_id)
    if doc is None:
        raise not_found("Поступление")
    require_posted(doc)
    drafts = reverse_movements(db, DocType.RECEIPT, doc.id)
    apply_movements(
        db,
        doc_type=DocType.RECEIPT,
        doc_id=doc.id,
        created_by=user.id,
        drafts=drafts,
        shortage_error_builder=unpost_would_negative,
    )
    mark_unposted(doc)
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_UNPOST", entity_type="receipt",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def cancel_receipt(db: Session, receipt_id: int, *, user: User) -> Receipt:
    """Отмена черновика: автор или администратор; POSTED нельзя (§9.4)."""
    doc = db.get(Receipt, receipt_id)
    if doc is None:
        raise not_found("Поступление")
    ensure_editable(doc)
    if user.role != "ADMIN" and doc.created_by != user.id:
        raise forbidden()
    doc.status = DocStatus.CANCELLED.value
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_CANCEL", entity_type="receipt",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


# --- Сериализация -------------------------------------------------------------

def get_receipt(db: Session, receipt_id: int) -> Receipt:
    doc = db.get(Receipt, receipt_id)
    if doc is None:
        raise not_found("Поступление")
    return doc


def receipt_out(db: Session, doc: Receipt, *, user: User) -> dict:
    supplier = db.get(Counterparty, doc.supplier_id)
    wh = db.get(Warehouse, doc.warehouse_id)
    see_price = can_see_field(user.role, "receipt", "price")
    see_amount = can_see_field(user.role, "receipt", "amount")
    see_total = can_see_field(user.role, "receipt", "total_amount")
    lines_out = []
    for line in db.scalars(select(ReceiptLine).where(ReceiptLine.receipt_id == doc.id)).all():
        nom = db.get(Nomenclature, line.material_id)
        item = {
            "id": line.id,
            "material_id": line.material_id,
            "name": nom.name if nom else f"#{line.material_id}",
            "sku": nom.sku if nom else "",
            "unit": nom.unit if nom else "шт",
            "qty": dec_qty(line.qty),
        }
        if see_price:
            item["price"] = dec_money(line.price)
        if see_amount:
            item["amount"] = dec_money(line.amount)
        lines_out.append(item)
    out = {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date.isoformat(),
        "supplier_id": doc.supplier_id,
        "supplier_name": supplier.name if supplier else None,
        "warehouse_id": doc.warehouse_id,
        "warehouse_name": wh.name if wh else None,
        "status": doc.status,
        "comment": doc.comment,
        "posted_at": doc.posted_at.isoformat(timespec="seconds") if doc.posted_at else None,
        "version": doc.version,
        "lines": lines_out,
    }
    if see_total:
        out["total_amount"] = dec_money(doc.total_amount)
    return out


def list_receipts(db: Session, *, user: User, status: str | None, q: str | None) -> list[dict]:
    stmt = select(Receipt).order_by(Receipt.id.desc())
    if status is not None:
        if status not in {s.value for s in DocStatus}:
            raise validation("Неизвестный статус документа.")
        stmt = stmt.where(Receipt.status == status)
    if q:
        stmt = stmt.where(Receipt.number.ilike(f"%{q}%"))
    docs = db.scalars(stmt).all()
    see_total = can_see_field(user.role, "receipt", "total_amount")
    suppliers = {
        c.id: c.name
        for c in db.scalars(
            select(Counterparty).where(
                Counterparty.id.in_({d.supplier_id for d in docs} or {0})
            )
        )
    }
    items = []
    for doc in docs:
        item = {
            "id": doc.id,
            "number": doc.number,
            "doc_date": doc.doc_date.isoformat(),
            "supplier_id": doc.supplier_id,
            "supplier_name": suppliers.get(doc.supplier_id),
            "status": doc.status,
            "status_ru": DOC_STATUS_RU[doc.status],
            "created_by": doc.created_by,
        }
        if see_total:
            item["total_amount"] = dec_money(doc.total_amount)
        items.append(item)
    return items
