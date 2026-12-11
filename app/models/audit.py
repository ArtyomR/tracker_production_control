"""Аудит и нумерация документов (spec.md FR-43, BR-13, BR-20).

audit_log — append-only: записи не изменяются и не удаляются.
document_sequences: PK (doc_type, year); номера включают год (ПН-2026-0001),
задания канбана — глобальная последовательность (T-0001).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, JSON
from sqlalchemy.orm import Mapped, mapped_column

from . import Base


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "action IN ('LOGIN','LOGOUT','DOC_CREATE','DOC_UPDATE','DOC_POST','DOC_POST_FAILED',"
            "'DOC_UNPOST','DOC_UNPOST_FAILED','DOC_CANCEL','TASK_CREATE','TASK_TRANSITION',"
            "'TASK_TRANSITION_FAILED','ENTITY_CREATE','ENTITY_UPDATE','DEMO_RESET','ACCESS_DENIED')",
            name="ck_audit_action",
        ),
    )


class DocumentSequence(Base):
    __tablename__ = "document_sequences"

    doc_type: Mapped[str] = mapped_column(String(20), primary_key=True)
    year: Mapped[int] = mapped_column(Integer, primary_key=True)  # 0 — глобальная (T-…)
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
