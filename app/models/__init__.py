"""Модели SQLAlchemy (spec.md §9.2) и общий Base."""
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


from .audit import AuditLog, DocumentSequence  # noqa: E402
from .core import (  # noqa: E402
    CompanySettings,
    Counterparty,
    Nomenclature,
    StockRule,
    User,
    Warehouse,
)
from .documents import (  # noqa: E402
    Adjustment,
    AdjustmentLine,
    Production,
    ProductionMaterialLine,
    Receipt,
    ReceiptLine,
    Shipment,
    ShipmentLine,
    Transfer,
    TransferLine,
)
from .specs import Specification, SpecificationItem  # noqa: E402
from .stock import StockBalance, StockMovement  # noqa: E402
from .tasks import ProductionTask  # noqa: E402

__all__ = [
    "Base",
    "AuditLog",
    "DocumentSequence",
    "CompanySettings",
    "Counterparty",
    "Nomenclature",
    "StockRule",
    "User",
    "Warehouse",
    "Adjustment",
    "AdjustmentLine",
    "Production",
    "ProductionMaterialLine",
    "Receipt",
    "ReceiptLine",
    "Shipment",
    "ShipmentLine",
    "Transfer",
    "TransferLine",
    "Specification",
    "SpecificationItem",
    "StockBalance",
    "StockMovement",
    "ProductionTask",
]
