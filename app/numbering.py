"""Автоматическая нумерация документов (spec.md BR-13).

Номера уникальны и не переиспользуются: счётчик в document_sequences
растёт монотонно, CANCELLED и отменённые проведения номер сохраняют.
Формат: ПН-2026-0001, ПР-…, ОТ-…, ПМ-…, ИН-…; задания — T-0001 (год=0).
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from .models import DocumentSequence
from .types import DocType

PREFIX = {
    DocType.RECEIPT: "ПН",
    DocType.PRODUCTION: "ПР",
    DocType.SHIPMENT: "ОТ",
    DocType.TRANSFER: "ПМ",
    DocType.ADJUSTMENT: "ИН",
    DocType.TASK: "T",
}


def moscow_year() -> int:
    """Год по Europe/Moscow (§1); при отсутствии tzdata — локальная дата."""
    try:
        return datetime.now(ZoneInfo("Europe/Moscow")).year
    except Exception:
        return datetime.now().year


def next_number(db: Session, doc_type: str) -> str:
    """Выдать следующий номер. Вызывать внутри транзакции — BEGIN IMMEDIATE
    сериализует конкурентные проведения, скачки номеров невозможны."""
    year = 0 if doc_type == DocType.TASK else moscow_year()
    row = db.get(DocumentSequence, (doc_type, year))
    if row is None:
        row = DocumentSequence(doc_type=doc_type, year=year, last_number=0)
        db.add(row)
        db.flush()
    row.last_number += 1
    prefix = PREFIX[doc_type]
    if year:
        return f"{prefix}-{year}-{row.last_number:04d}"
    return f"{prefix}-{row.last_number:04d}"
