"""Общий пайплайн проведения/отмены (spec.md §10.7, FR-44).

Проведение: статус DRAFT → проверки → движения (контроль неотрицательности)
→ суммы/снимки → POSTED → аудит. Отмена: обратные движения с проверкой
UNPOST_WOULD_NEGATIVE → DRAFT. Транзакцию открывает запрос (BEGIN IMMEDIATE),
commit делает get_db в конце запроса. Документы передаются утиной типизацией
(у всех шапок есть status/posted_at).
"""
from __future__ import annotations

from .errors import doc_status, immutable_document
from .types import DOC_STATUS_RU, DocStatus, utcnow


def ensure_editable(doc) -> None:
    """Редактирование/удаление черновика (BR-05): POSTED → IMMUTABLE_DOCUMENT,
    CANCELLED → DOC_STATUS."""
    if doc.status == DocStatus.POSTED.value:
        raise immutable_document()
    if doc.status == DocStatus.CANCELLED.value:
        raise doc_status(DOC_STATUS_RU["CANCELLED"])


def ensure_draft(doc, *, context: str = "Операция") -> None:
    """Операция (проведение) допустима только для черновика: повторное
    проведение POSTED и операции над CANCELLED → DOC_STATUS.
    Для редактирования/удаления POSTED используется ensure_editable (BR-05).
    """
    if doc.status == DocStatus.POSTED.value:
        raise doc_status(DOC_STATUS_RU["POSTED"])
    if doc.status == DocStatus.CANCELLED.value:
        raise doc_status(DOC_STATUS_RU["CANCELLED"])


def require_posted(doc) -> None:
    """Для отмены проведения документ должен быть проведён."""
    if doc.status != DocStatus.POSTED.value:
        raise doc_status(DOC_STATUS_RU.get(doc.status, doc.status))


def mark_posted(doc) -> None:
    doc.status = DocStatus.POSTED.value
    doc.posted_at = utcnow()


def mark_unposted(doc) -> None:
    doc.status = DocStatus.DRAFT.value
    doc.posted_at = None
