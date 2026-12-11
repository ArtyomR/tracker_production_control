"""Склад: остатки, движения, стоимость, перемещения, инвентаризация, экспорт (§10.3–10.5)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from ..auth.deps import require, require_any
from ..db import get_db
from ..models import User
from . import service
from . import transfers_adjustments as ta
from .transfers_adjustments import AdjustmentCreate, TransferCreate, TransferUpdate

router = APIRouter(tags=["stock"])


@router.get("/stock")
def get_stock(
    warehouse_id: int | None = None,
    type_: str | None = Query(default=None, alias="type"),
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("stock.view.materials", "stock.view.workshop", "stock.view.products")
    ),
):
    rows = service.list_stock(db, user=user, warehouse_id=warehouse_id, type_=type_, q=q)
    return {"items": rows}


@router.get("/stock/movements")
def get_stock_movements(
    nomenclature_id: int | None = None,
    warehouse_id: int | None = None,
    doc_type: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(
        require_any("stock.view.materials", "stock.view.workshop", "stock.view.products")
    ),
):
    rows = service.list_movements(
        db,
        user=user,
        nomenclature_id=nomenclature_id,
        warehouse_id=warehouse_id,
        doc_type=doc_type,
        limit=limit,
        offset=offset,
    )
    return {"items": rows}


@router.get("/stock/value")
def get_stock_value(
    db: Session = Depends(get_db),
    user: User = Depends(require("stock.value.view")),
):
    return service.stock_value(db)


# --- Экспорт остатков (Should, §10.5) ---------------------------------------------

@router.get("/export/stock.csv")
def export_stock_csv(
    db: Session = Depends(get_db),
    user: User = Depends(require("stock.export")),
):
    rows = service.list_stock(db, user=user, warehouse_id=None, type_=None, q=None)
    # Разделитель «;» и BOM — чтобы корректно открывалось в Excel с русскими данными.
    lines = ["Склад;Артикул;Наименование;Тип;Ед.;Количество;Средняя себестоимость;Стоимость;Минимум"]
    for r in rows:
        lines.append(
            ";".join(
                [
                    r["warehouse"],
                    r["sku"],
                    r["name"],
                    r["type"],
                    r["unit"],
                    r["qty"],
                    r.get("avg_cost", ""),
                    r.get("value", ""),
                    r["min_qty"],
                ]
            )
        )
    content = "\ufeff" + "\n".join(lines) + "\n"
    filename = f"stock_{date.today().isoformat()}.csv"
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --- Перемещения (FR-25) -----------------------------------------------------------

@router.get("/transfers")
def list_transfers(
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.view")),
):
    return {"items": ta.list_transfers(db, user=user, status=status, q=q)}


@router.post("/transfers", status_code=201)
def create_transfer(
    data: TransferCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    doc = ta.create_transfer(db, data, user=user)
    return ta.transfer_out(db, doc, user=user)


@router.get("/transfers/{transfer_id}")
def get_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.view")),
):
    doc = ta.get_transfer(db, transfer_id)
    return ta.transfer_out(db, doc, user=user)


@router.patch("/transfers/{transfer_id}")
def update_transfer(
    transfer_id: int,
    data: TransferUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    doc = ta.update_transfer(db, transfer_id, data, user=user)
    return ta.transfer_out(db, doc, user=user)


@router.post("/transfers/{transfer_id}/post")
def post_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.post")),
):
    doc = ta.post_transfer(db, transfer_id, user=user)
    return ta.transfer_out(db, doc, user=user)


@router.post("/transfers/{transfer_id}/unpost")
def unpost_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    doc = ta.unpost_transfer(db, transfer_id, user=user)
    return ta.transfer_out(db, doc, user=user)


@router.post("/transfers/{transfer_id}/cancel")
def cancel_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("transfers.manage")),
):
    doc = ta.cancel_transfer(db, transfer_id, user=user)
    return ta.transfer_out(db, doc, user=user)


# --- Инвентаризация (FR-26) ----------------------------------------------------------

@router.get("/adjustments")
def list_adjustments(
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.view")),
):
    return {"items": ta.list_adjustments(db, user=user, status=status, q=q)}


@router.post("/adjustments", status_code=201)
def create_adjustment(
    data: AdjustmentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.manage")),
):
    doc = ta.create_adjustment(db, data, user=user)
    return ta.adjustment_out(db, doc, user=user)


@router.get("/adjustments/{adjustment_id}")
def get_adjustment(
    adjustment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.view")),
):
    doc = ta.get_adjustment(db, adjustment_id)
    return ta.adjustment_out(db, doc, user=user)


@router.post("/adjustments/{adjustment_id}/post")
def post_adjustment(
    adjustment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.post")),
):
    doc = ta.post_adjustment(db, adjustment_id, user=user)
    return ta.adjustment_out(db, doc, user=user)


@router.post("/adjustments/{adjustment_id}/unpost")
def unpost_adjustment(
    adjustment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("doc.unpost")),
):
    doc = ta.unpost_adjustment(db, adjustment_id, user=user)
    return ta.adjustment_out(db, doc, user=user)


@router.post("/adjustments/{adjustment_id}/cancel")
def cancel_adjustment(
    adjustment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require("adjustments.manage")),
):
    doc = ta.cancel_adjustment(db, adjustment_id, user=user)
    return ta.adjustment_out(db, doc, user=user)
