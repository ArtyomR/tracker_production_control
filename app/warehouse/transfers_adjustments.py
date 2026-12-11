"""Перемещения и инвентаризация (spec.md FR-25, FR-26, BR-17, BR-24).

Перемещение переносит среднюю себестоимость: TRANSFER_OUT фиксирует среднюю
источника, TRANSFER_IN пересчитывает среднюю приемника (§8.2) — суммарная
стоимость пары складов не меняется (AC-21).
Инвентаризация: расхождение факт−учет; списание по текущей средней,
дооприходование по средней (или вводной цене при нулевом остатке);
fact_qty >= 0 делает минус физически невозможным (BR-24, AC-22).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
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
    Adjustment,
    AdjustmentLine,
    Nomenclature,
    StockBalance,
    StockMovement,
    Transfer,
    TransferLine,
    User,
    Warehouse,
)
from ..numbering import next_number
from ..posting import ensure_draft, ensure_editable, mark_posted, mark_unposted, require_posted
from ..serialize import dec_cost, dec_money, dec_qty
from ..types import (
    DOC_STATUS_RU,
    DocStatus,
    DocType,
    MovementType,
    utcnow,
)
from ..warehouse.stock_engine import (
    AVG_QUANT,
    MONEY_QUANT,
    MovementDraft,
    apply_movements,
    reverse_movements,
)


# --- Схемы входа ---------------------------------------------------------------

class TransferLineIn(BaseModel):
    nomenclature_id: int
    qty: str = Field(pattern=r"^\d+(\.\d{1,3})?$")


class TransferCreate(BaseModel):
    doc_date: date | None = None
    from_warehouse_id: int
    to_warehouse_id: int
    comment: str | None = Field(default=None, max_length=500)
    lines: list[TransferLineIn] = []
    version: int | None = None


class TransferUpdate(BaseModel):
    doc_date: date | None = None
    from_warehouse_id: int | None = None
    to_warehouse_id: int | None = None
    comment: str | None = Field(default=None, max_length=500)
    lines: list[TransferLineIn] | None = None
    version: int | None = None


class AdjustmentLineIn(BaseModel):
    nomenclature_id: int
    fact_qty: str = Field(pattern=r"^\d+(\.\d{1,3})?$")  # BR-24: >= 0
    unit_cost: str | None = Field(default=None, pattern=r"^\d+(\.\d{1,2})?$")


class AdjustmentCreate(BaseModel):
    doc_date: date | None = None
    warehouse_id: int
    comment: str | None = Field(default=None, max_length=500)
    lines: list[AdjustmentLineIn] = []
    version: int | None = None


class AdjustmentUpdate(BaseModel):
    doc_date: date | None = None
    comment: str | None = Field(default=None, max_length=500)
    lines: list[AdjustmentLineIn] | None = None
    version: int | None = None


def _parse_qty(value: str) -> Decimal:
    d = Decimal(value)
    if d <= 0:
        raise negative_qty()
    return d


def _nomens_map(db: Session, ids: list[int]) -> dict[int, Nomenclature]:
    nomens = {
        n.id: n
        for n in db.scalars(select(Nomenclature).where(Nomenclature.id.in_(ids or [0]))).all()
    }
    for nom_id in ids:
        if nom_id not in nomens:
            raise not_found("Номенклатура")
    return nomens


def _check_duplicate(ids: list[int], nomens: dict[int, Nomenclature]) -> None:
    seen: set[int] = set()
    for nom_id in ids:
        if nom_id in seen:
            raise duplicate_line(nomens[nom_id].name)
        seen.add(nom_id)


# --- Перемещения (FR-25) ---------------------------------------------------------

def validate_transfer_data(
    db: Session, *, from_warehouse_id: int | None, to_warehouse_id: int | None, lines: list[dict]
) -> None:
    if not from_warehouse_id or not to_warehouse_id:
        raise required_field("склады перемещения")
    if from_warehouse_id == to_warehouse_id:
        raise validation("Склад-источник и склад-приемник должны различаться.")
    if db.get(Warehouse, from_warehouse_id) is None or db.get(Warehouse, to_warehouse_id) is None:
        raise required_field("склады перемещения")
    if not lines:
        raise required_field("строку табличной части")
    nomens = _nomens_map(db, [l["nomenclature_id"] for l in lines])
    _check_duplicate([l["nomenclature_id"] for l in lines], nomens)
    # BR-17/FR-05: типы складов соответствуют номенклатуре — материалы
    # ходят между MATERIALS/WORKSHOP, готовая продукция — только между FINISHED.
    src = db.get(Warehouse, from_warehouse_id)
    dst = db.get(Warehouse, to_warehouse_id)
    for line in lines:
        nom = nomens[line["nomenclature_id"]]
        if nom.type == "PRODUCT":
            if src.type != "FINISHED" or dst.type != "FINISHED":
                raise warehouse_type(src.name if src.type != "FINISHED" else dst.name)
        else:  # MATERIAL
            allowed = {"MATERIALS", "WORKSHOP"}
            if src.type not in allowed:
                raise warehouse_type(src.name)
            if dst.type not in allowed:
                raise warehouse_type(dst.name)


def _transfer_lines_from_payload(payload_lines) -> list[dict]:
    return [
        {"nomenclature_id": l.nomenclature_id, "qty": _parse_qty(l.qty)}
        for l in payload_lines
    ]


def create_transfer(db: Session, data, *, user: User) -> Transfer:
    lines = _transfer_lines_from_payload(data.lines)
    validate_transfer_data(
        db,
        from_warehouse_id=data.from_warehouse_id,
        to_warehouse_id=data.to_warehouse_id,
        lines=lines,
    )
    doc = Transfer(
        number=next_number(db, DocType.TRANSFER),
        doc_date=data.doc_date or date.today(),
        from_warehouse_id=data.from_warehouse_id,
        to_warehouse_id=data.to_warehouse_id,
        status=DocStatus.DRAFT.value,
        comment=data.comment,
        created_by=user.id,
        created_at=utcnow(),
        version=1,
    )
    db.add(doc)
    db.flush()
    for line in lines:
        db.add(
            TransferLine(
                transfer_id=doc.id,
                nomenclature_id=line["nomenclature_id"],
                qty=line["qty"],
                unit_cost=0,
                amount=0,
            )
        )
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_CREATE", entity_type="transfer",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def get_transfer(db: Session, transfer_id: int) -> Transfer:
    doc = db.get(Transfer, transfer_id)
    if doc is None:
        raise not_found("Перемещение")
    return doc


def update_transfer(db: Session, transfer_id: int, data, *, user: User) -> Transfer:
    doc = get_transfer(db, transfer_id)
    ensure_editable(doc)
    if data.version is not None and data.version != doc.version:
        raise concurrent_update()
    from_id = data.from_warehouse_id if data.from_warehouse_id is not None else doc.from_warehouse_id
    to_id = data.to_warehouse_id if data.to_warehouse_id is not None else doc.to_warehouse_id
    if data.lines is not None:
        lines = _transfer_lines_from_payload(data.lines)
    else:
        lines = [
            {"nomenclature_id": l.nomenclature_id, "qty": l.qty}
            for l in db.scalars(select(TransferLine).where(TransferLine.transfer_id == doc.id))
        ]
    validate_transfer_data(db, from_warehouse_id=from_id, to_warehouse_id=to_id, lines=lines)
    doc.from_warehouse_id = from_id
    doc.to_warehouse_id = to_id
    if data.doc_date is not None:
        doc.doc_date = data.doc_date
    if data.comment is not None:
        doc.comment = data.comment
    for old in db.scalars(select(TransferLine).where(TransferLine.transfer_id == doc.id)):
        db.delete(old)
    db.flush()
    for line in lines:
        db.add(
            TransferLine(
                transfer_id=doc.id,
                nomenclature_id=line["nomenclature_id"],
                qty=line["qty"],
                unit_cost=0,
                amount=0,
            )
        )
    doc.version += 1
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_UPDATE", entity_type="transfer",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def post_transfer(db: Session, transfer_id: int, *, user: User) -> Transfer:
    """Проведение: TRANSFER_OUT фиксирует среднюю источника, TRANSFER_IN
    переносит ее на приемник с пересчетом средней (FR-25, AC-21)."""
    doc = get_transfer(db, transfer_id)
    ensure_draft(doc)
    lines = db.scalars(select(TransferLine).where(TransferLine.transfer_id == doc.id)).all()
    validate_transfer_data(
        db,
        from_warehouse_id=doc.from_warehouse_id,
        to_warehouse_id=doc.to_warehouse_id,
        lines=[{"nomenclature_id": l.nomenclature_id, "qty": l.qty} for l in lines],
    )
    out_drafts = [
        MovementDraft(
            warehouse_id=doc.from_warehouse_id,
            nomenclature_id=line.nomenclature_id,
            qty_delta=-line.qty,
            movement_type=MovementType.TRANSFER_OUT,
            unit_cost=None,  # текущая средняя источника
            doc_line_id=line.id,
        )
        for line in lines
    ]
    movements = apply_movements(
        db, doc_type=DocType.TRANSFER, doc_id=doc.id, created_by=user.id, drafts=out_drafts
    )
    out_cost_by_line = {m.doc_line_id: m.unit_cost for m in movements}

    in_drafts: list[MovementDraft] = []
    for line in lines:
        raw_cost = out_cost_by_line.get(line.id) or Decimal(0)
        unit_cost = raw_cost.quantize(AVG_QUANT, rounding=ROUND_HALF_UP)
        line.unit_cost = unit_cost
        line.amount = (line.qty * unit_cost).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        in_drafts.append(
            MovementDraft(
                warehouse_id=doc.to_warehouse_id,
                nomenclature_id=line.nomenclature_id,
                qty_delta=line.qty,
                movement_type=MovementType.TRANSFER_IN,
                unit_cost=unit_cost,
                doc_line_id=line.id,
            )
        )
    apply_movements(
        db, doc_type=DocType.TRANSFER, doc_id=doc.id, created_by=user.id, drafts=in_drafts
    )
    mark_posted(doc)
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_POST", entity_type="transfer",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def unpost_transfer(db: Session, transfer_id: int, *, user: User) -> Transfer:
    doc = get_transfer(db, transfer_id)
    require_posted(doc)
    drafts = reverse_movements(db, DocType.TRANSFER, doc.id)
    apply_movements(
        db,
        doc_type=DocType.TRANSFER,
        doc_id=doc.id,
        created_by=user.id,
        drafts=drafts,
        shortage_error_builder=unpost_would_negative,
    )
    for line in db.scalars(select(TransferLine).where(TransferLine.transfer_id == doc.id)):
        line.unit_cost = 0
        line.amount = 0
    mark_unposted(doc)
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_UNPOST", entity_type="transfer",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def cancel_transfer(db: Session, transfer_id: int, *, user: User) -> Transfer:
    doc = get_transfer(db, transfer_id)
    ensure_editable(doc)
    if user.role != "ADMIN" and doc.created_by != user.id:
        raise forbidden()
    doc.status = DocStatus.CANCELLED.value
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_CANCEL", entity_type="transfer",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def list_transfers(db: Session, *, user: User, status: str | None, q: str | None) -> list[dict]:
    stmt = select(Transfer).order_by(Transfer.id.desc())
    if status is not None:
        if status not in {s.value for s in DocStatus}:
            raise validation("Неизвестный статус документа.")
        stmt = stmt.where(Transfer.status == status)
    if q:
        stmt = stmt.where(Transfer.number.ilike(f"%{q}%"))
    docs = db.scalars(stmt).all()
    whs = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}
    return [
        {
            "id": d.id,
            "number": d.number,
            "doc_date": d.doc_date.isoformat(),
            "from_warehouse_name": whs.get(d.from_warehouse_id),
            "to_warehouse_name": whs.get(d.to_warehouse_id),
            "status": d.status,
            "status_ru": DOC_STATUS_RU[d.status],
        }
        for d in docs
    ]


def transfer_out(db: Session, doc: Transfer, *, user: User) -> dict:
    whs = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}
    nomens = {n.id: n for n in db.scalars(select(Nomenclature)).all()}
    lines_out = []
    for line in db.scalars(select(TransferLine).where(TransferLine.transfer_id == doc.id)):
        nom = nomens.get(line.nomenclature_id)
        lines_out.append(
            {
                "id": line.id,
                "nomenclature_id": line.nomenclature_id,
                "name": nom.name if nom else f"#{line.nomenclature_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "qty": dec_qty(line.qty),
                "unit_cost": dec_cost(line.unit_cost),
                "amount": dec_money(line.amount),
            }
        )
    return {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date.isoformat(),
        "from_warehouse_id": doc.from_warehouse_id,
        "from_warehouse_name": whs.get(doc.from_warehouse_id),
        "to_warehouse_id": doc.to_warehouse_id,
        "to_warehouse_name": whs.get(doc.to_warehouse_id),
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment,
        "posted_at": doc.posted_at.isoformat(timespec="seconds") if doc.posted_at else None,
        "version": doc.version,
        "lines": lines_out,
    }


# --- Инвентаризация (FR-26, AC-22, BR-24) ------------------------------------------

def create_adjustment(db: Session, data, *, user: User) -> Adjustment:
    if not data.warehouse_id:
        raise required_field("склад")
    if db.get(Warehouse, data.warehouse_id) is None:
        raise required_field("склад")
    if not data.lines:
        raise required_field("строку табличной части")
    parsed = []
    for l in data.lines:
        fact = Decimal(l.fact_qty)
        if fact < 0:
            raise negative_qty()  # BR-24: отрицательный входящий остаток запрещен
        parsed.append(
            {
                "nomenclature_id": l.nomenclature_id,
                "fact_qty": fact,
                "input_unit_cost": Decimal(l.unit_cost) if l.unit_cost else None,
            }
        )
    nomens = _nomens_map(db, [l["nomenclature_id"] for l in parsed])
    _check_duplicate([l["nomenclature_id"] for l in parsed], nomens)
    doc = Adjustment(
        number=next_number(db, DocType.ADJUSTMENT),
        doc_date=data.doc_date or date.today(),
        warehouse_id=data.warehouse_id,
        status=DocStatus.DRAFT.value,
        comment=data.comment,
        created_by=user.id,
        created_at=utcnow(),
        version=1,
    )
    db.add(doc)
    db.flush()
    for line in parsed:
        balance = db.get(StockBalance, (doc.warehouse_id, line["nomenclature_id"]))
        book = balance.qty if balance else Decimal(0)
        db.add(
            AdjustmentLine(
                adjustment_id=doc.id,
                nomenclature_id=line["nomenclature_id"],
                book_qty=book,
                fact_qty=line["fact_qty"],
                diff_qty=line["fact_qty"] - book,
                # вводная цена оприходования хранится до проведения
                unit_cost=line["input_unit_cost"] or 0,
                amount=0,
            )
        )
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_CREATE", entity_type="adjustment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def get_adjustment(db: Session, adjustment_id: int) -> Adjustment:
    doc = db.get(Adjustment, adjustment_id)
    if doc is None:
        raise not_found("Инвентаризация")
    return doc


def update_adjustment(db: Session, adjustment_id: int, data, *, user: User) -> Adjustment:
    """Правка черновика инвентаризации: строки пересоздаются, учетное
    количество переснимается с текущего остатка склада."""
    doc = get_adjustment(db, adjustment_id)
    ensure_editable(doc)
    if data.version is not None and data.version != doc.version:
        raise concurrent_update()
    if data.doc_date is not None:
        doc.doc_date = data.doc_date
    if data.comment is not None:
        doc.comment = data.comment
    if data.lines is not None:
        parsed = []
        for l in data.lines:
            fact = Decimal(l.fact_qty)
            if fact < 0:
                raise negative_qty()  # BR-24
            parsed.append(
                {
                    "nomenclature_id": l.nomenclature_id,
                    "fact_qty": fact,
                    "input_unit_cost": Decimal(l.unit_cost) if l.unit_cost else None,
                }
            )
        nomens = _nomens_map(db, [l["nomenclature_id"] for l in parsed])
        _check_duplicate([l["nomenclature_id"] for l in parsed], nomens)
        for old in db.scalars(
            select(AdjustmentLine).where(AdjustmentLine.adjustment_id == doc.id)
        ):
            db.delete(old)
        db.flush()
        for line in parsed:
            balance = db.get(StockBalance, (doc.warehouse_id, line["nomenclature_id"]))
            book = balance.qty if balance else Decimal(0)
            db.add(
                AdjustmentLine(
                    adjustment_id=doc.id,
                    nomenclature_id=line["nomenclature_id"],
                    book_qty=book,
                    fact_qty=line["fact_qty"],
                    diff_qty=line["fact_qty"] - book,
                    unit_cost=line["input_unit_cost"] or 0,
                    amount=0,
                )
            )
    doc.version += 1
    db.flush()
    log_action(
        db, user_id=user.id, action="DOC_UPDATE", entity_type="adjustment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def post_adjustment(db: Session, adjustment_id: int, *, user: User) -> Adjustment:
    """Проведение: учетное количество сверяется с текущим остатком, diff = факт − учет.
    Списание — по текущей средней; дооприходование — по средней, а при нулевом
    остатке — по вводной цене строки (обязательна). AC-22."""
    doc = get_adjustment(db, adjustment_id)
    ensure_draft(doc)
    lines = db.scalars(select(AdjustmentLine).where(AdjustmentLine.adjustment_id == doc.id)).all()
    if not lines:
        raise required_field("строку табличной части")
    drafts: list[MovementDraft] = []
    for line in lines:
        balance = db.get(StockBalance, (doc.warehouse_id, line.nomenclature_id))
        book = balance.qty if balance else Decimal(0)
        if line.book_qty != book:
            raise concurrent_update()
        if line.fact_qty < 0:  # BR-24 (страховка: CHECK fact_qty >= 0 в БД)
            raise negative_qty()
        diff = line.fact_qty - book
        line.book_qty = book
        line.diff_qty = diff
        input_cost = line.unit_cost if line.unit_cost else None
        if diff < 0:
            avg = (balance.avg_cost if balance else Decimal(0)).quantize(
                AVG_QUANT, rounding=ROUND_HALF_UP
            )
            drafts.append(
                MovementDraft(
                    warehouse_id=doc.warehouse_id,
                    nomenclature_id=line.nomenclature_id,
                    qty_delta=diff,
                    movement_type=MovementType.ADJUSTMENT,
                    unit_cost=None,  # списание по текущей средней
                    doc_line_id=line.id,
                )
            )
            line.unit_cost = avg
        elif diff > 0:
            avg = (balance.avg_cost if balance else Decimal(0)).quantize(
                AVG_QUANT, rounding=ROUND_HALF_UP
            )
            if avg > 0:
                unit_cost = avg
            elif input_cost is not None:
                unit_cost = input_cost.quantize(AVG_QUANT, rounding=ROUND_HALF_UP)
            else:
                raise required_field("цену оприходования")  # §8-б: остатка не было
            drafts.append(
                MovementDraft(
                    warehouse_id=doc.warehouse_id,
                    nomenclature_id=line.nomenclature_id,
                    qty_delta=diff,
                    movement_type=MovementType.ADJUSTMENT,
                    unit_cost=unit_cost,
                    doc_line_id=line.id,
                )
            )
            line.unit_cost = unit_cost
        else:
            line.unit_cost = 0
        line.amount = (abs(diff) * line.unit_cost).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if drafts:
        apply_movements(
            db, doc_type=DocType.ADJUSTMENT, doc_id=doc.id, created_by=user.id, drafts=drafts
        )
    mark_posted(doc)
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_POST", entity_type="adjustment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def unpost_adjustment(db: Session, adjustment_id: int, *, user: User) -> Adjustment:
    doc = get_adjustment(db, adjustment_id)
    require_posted(doc)
    drafts = reverse_movements(db, DocType.ADJUSTMENT, doc.id)
    apply_movements(
        db,
        doc_type=DocType.ADJUSTMENT,
        doc_id=doc.id,
        created_by=user.id,
        drafts=drafts,
        shortage_error_builder=unpost_would_negative,
    )
    for line in db.scalars(select(AdjustmentLine).where(AdjustmentLine.adjustment_id == doc.id)):
        line.unit_cost = 0
        line.amount = 0
    mark_unposted(doc)
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_UNPOST", entity_type="adjustment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def cancel_adjustment(db: Session, adjustment_id: int, *, user: User) -> Adjustment:
    doc = get_adjustment(db, adjustment_id)
    ensure_editable(doc)
    if user.role != "ADMIN" and doc.created_by != user.id:
        raise forbidden()
    doc.status = DocStatus.CANCELLED.value
    doc.version += 1
    log_action(
        db, user_id=user.id, action="DOC_CANCEL", entity_type="adjustment",
        entity_id=doc.id, details={"number": doc.number},
    )
    return doc


def list_adjustments(db: Session, *, user: User, status: str | None, q: str | None) -> list[dict]:
    stmt = select(Adjustment).order_by(Adjustment.id.desc())
    if status is not None:
        if status not in {s.value for s in DocStatus}:
            raise validation("Неизвестный статус документа.")
        stmt = stmt.where(Adjustment.status == status)
    if q:
        stmt = stmt.where(Adjustment.number.ilike(f"%{q}%"))
    docs = db.scalars(stmt).all()
    whs = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}
    return [
        {
            "id": d.id,
            "number": d.number,
            "doc_date": d.doc_date.isoformat(),
            "warehouse_name": whs.get(d.warehouse_id),
            "status": d.status,
            "status_ru": DOC_STATUS_RU[d.status],
        }
        for d in docs
    ]


def adjustment_out(db: Session, doc: Adjustment, *, user: User) -> dict:
    whs = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}
    nomens = {n.id: n for n in db.scalars(select(Nomenclature)).all()}
    lines_out = []
    for line in db.scalars(select(AdjustmentLine).where(AdjustmentLine.adjustment_id == doc.id)):
        nom = nomens.get(line.nomenclature_id)
        lines_out.append(
            {
                "id": line.id,
                "nomenclature_id": line.nomenclature_id,
                "name": nom.name if nom else f"#{line.nomenclature_id}",
                "sku": nom.sku if nom else "",
                "unit": nom.unit if nom else "шт",
                "book_qty": dec_qty(line.book_qty),
                "fact_qty": dec_qty(line.fact_qty),
                "diff_qty": dec_qty(line.diff_qty),
                "unit_cost": dec_cost(line.unit_cost),
                "amount": dec_money(line.amount),
            }
        )
    return {
        "id": doc.id,
        "number": doc.number,
        "doc_date": doc.doc_date.isoformat(),
        "warehouse_id": doc.warehouse_id,
        "warehouse_name": whs.get(doc.warehouse_id),
        "status": doc.status,
        "status_ru": DOC_STATUS_RU[doc.status],
        "comment": doc.comment,
        "posted_at": doc.posted_at.isoformat(timespec="seconds") if doc.posted_at else None,
        "version": doc.version,
        "lines": lines_out,
    }
