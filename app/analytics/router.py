"""Дашборды ролей: /api/v1/dashboard/* (spec.md §10.5)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth.deps import require
from ..db import get_db
from ..models import User
from . import dashboard

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/purchaser")
def dashboard_purchaser(
    db: Session = Depends(get_db),
    user: User = Depends(require("dashboard.purchaser")),
):
    return dashboard.dashboard_purchaser(db, user=user)


@router.get("/storekeeper")
def dashboard_storekeeper(
    db: Session = Depends(get_db),
    user: User = Depends(require("dashboard.storekeeper")),
):
    return dashboard.dashboard_storekeeper(db, user=user)


@router.get("/production")
def dashboard_production(
    db: Session = Depends(get_db),
    user: User = Depends(require("dashboard.production")),
):
    return dashboard.dashboard_production(db, user=user)


@router.get("/sales")
def dashboard_sales(
    db: Session = Depends(get_db),
    user: User = Depends(require("dashboard.sales")),
):
    return dashboard.dashboard_sales(db, user=user)


@router.get("/director")
def dashboard_director(
    month: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require("dashboard.director")),
):
    return dashboard.dashboard_director(db, user=user, month=month)
