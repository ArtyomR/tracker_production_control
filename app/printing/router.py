"""Печатные формы (spec.md FR-39..FR-41, D-03).

Формы — демонстрационные образцы, не юридически значимые (§1).
HTML A4, печать через браузер; серверный PDF вне scope (A-15).
Права: по матрице §4.2/§4.3; кладовщику ТОРГ-12 недоступна (цены продажи),
производственнику акты выпуска/списания рендерятся без денежных полей (BR-11).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.deps import require, require_any
from ..db import get_db
from ..errors import forbidden
from ..models import CompanySettings, User
from ..production import service as production_service
from ..procurement import service as procurement_service
from ..sales import service as sales_service
from ..templating import templates

router = APIRouter(prefix="/print", tags=["print"])


def _settings(db: Session) -> CompanySettings | None:
    return db.scalars(select(CompanySettings).limit(1)).first()


def _receipt_ctx(db: Session, receipt_id: int, user: User) -> dict:
    doc = procurement_service.get_receipt(db, receipt_id)
    out = procurement_service.receipt_out(db, doc, user=user)
    return {"doc": out, "kind": "receipt"}


def _production_ctx(db: Session, production_id: int, user: User) -> dict:
    doc = production_service.get_production(db, production_id)
    out = production_service.production_out(db, doc, user=user)
    return {"doc": out, "kind": "production"}


def _shipment_ctx(db: Session, shipment_id: int, user: User) -> dict:
    doc = sales_service.get_shipment(db, shipment_id)
    out = sales_service.shipment_out(db, doc, user=user)
    return {"doc": out, "kind": "shipment"}


def _render(request: Request, db: Session, user: User, template: str, ctx: dict, title: str):
    settings = _settings(db)
    kind = ctx["kind"]
    doc_id = ctx["doc"]["id"]
    back = {
        "receipt": f"/receipts/{doc_id}",
        "production": f"/productions/{doc_id}",
        "shipment": f"/shipments/{doc_id}",
    }.get(kind, "/")
    return templates.TemplateResponse(
        request,
        template,
        {
            **ctx,
            "org": settings,
            "print_title": title,
            "is_draft": ctx["doc"]["status"] == "DRAFT",
            "back_url": back,
        },
    )


@router.get("/receipt/{receipt_id}")
def print_receipt(
    request: Request,
    receipt_id: int,
    form: str = Query(default="order", pattern="^(order|invoice)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("print.receipt")),
):
    ctx = _receipt_ctx(db, receipt_id, user)
    if form == "invoice":
        return _render(request, db, user, "print/receipt_invoice.html", ctx,
                       "Товарная накладная")
    return _render(request, db, user, "print/receipt_order.html", ctx, "Приходный ордер")


@router.get("/production/{production_id}")
def print_production(
    request: Request,
    production_id: int,
    form: str = Query(default="writeoff", pattern="^(writeoff|output)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("print.production")),
):
    ctx = _production_ctx(db, production_id, user)
    if form == "output":
        return _render(request, db, user, "print/production_output.html", ctx,
                       "Акт выпуска готовой продукции")
    return _render(request, db, user, "print/production_writeoff.html", ctx,
                   "Акт списания материалов")


@router.get("/shipment/{shipment_id}")
def print_shipment(
    request: Request,
    shipment_id: int,
    form: str = Query(default="torg12", pattern="^(torg12|order)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_any("print.shipment")),
):
    # Кладовщик не видит цены продажи → ТОРГ-12 ему недоступна (§4.3);
    # расходный ордер рендерится без денежных колонок его сериализацией.
    if user.role == "STOREKEEPER" and form == "torg12":
        raise forbidden()
    ctx = _shipment_ctx(db, shipment_id, user)
    if form == "order":
        return _render(request, db, user, "print/shipment_order.html", ctx,
                       "Расходный ордер")
    return _render(request, db, user, "print/shipment_torg12.html", ctx, "ТОРГ-12")
