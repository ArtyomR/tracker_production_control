"""Типы хранения и перечисления домена.

Decimal хранится в SQLite как масштабированный INTEGER, без float
(spec.md §8, §9.1): количество ×10³ (3 знака), деньги ×10², средняя
себестоимость ×10⁴. Округление — половина вверх (ROUND_HALF_UP).
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from sqlalchemy import Integer, TypeDecorator


def utcnow() -> datetime:
    """Наивный UTC (SQLite DateTime не хранит смещение)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ScaledInt(TypeDecorator):
    """Decimal ↔ масштабированный INTEGER. Точное целочисленное представление."""

    impl = Integer
    cache_ok = True

    def __init__(self, scale: int) -> None:
        self.scale = scale
        self._factor = Decimal(10) ** scale
        super().__init__()

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, Decimal):
            value = Decimal(str(value))
        return int((value * self._factor).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return Decimal(value).scaleb(-self.scale)


def qty_type() -> ScaledInt:
    """Количество, 3 знака."""
    return ScaledInt(3)


def money_type() -> ScaledInt:
    """Деньги, 2 знака."""
    return ScaledInt(2)


def avg_cost_type() -> ScaledInt:
    """Средняя себестоимость, 4 знака."""
    return ScaledInt(4)


class Role(str, Enum):
    ADMIN = "ADMIN"
    PURCHASER = "PURCHASER"
    STOREKEEPER = "STOREKEEPER"
    PRODUCTION = "PRODUCTION"
    SALES = "SALES"
    DIRECTOR = "DIRECTOR"


ROLE_RU = {
    "ADMIN": "Администратор",
    "PURCHASER": "Закупщик",
    "STOREKEEPER": "Кладовщик",
    "PRODUCTION": "Производственник",
    "SALES": "Продажник",
    "DIRECTOR": "Руководитель",
}


class WarehouseType(str, Enum):
    MATERIALS = "MATERIALS"
    WORKSHOP = "WORKSHOP"
    FINISHED = "FINISHED"


WAREHOUSE_TYPE_RU = {"MATERIALS": "Материалы", "WORKSHOP": "Цех", "FINISHED": "Готовая продукция"}


class NomenclatureType(str, Enum):
    MATERIAL = "MATERIAL"
    PRODUCT = "PRODUCT"


NOMENCLATURE_TYPE_RU = {"MATERIAL": "Материал", "PRODUCT": "Готовая продукция"}


class SpecStatus(str, Enum):
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class DocStatus(str, Enum):
    DRAFT = "DRAFT"
    POSTED = "POSTED"
    CANCELLED = "CANCELLED"


DOC_STATUS_RU = {"DRAFT": "Черновик", "POSTED": "Проведен", "CANCELLED": "Отменен"}


class MovementType(str, Enum):
    OPENING = "OPENING"
    RECEIPT = "RECEIPT"
    PRODUCTION_CONSUMPTION = "PRODUCTION_CONSUMPTION"
    PRODUCTION_OUTPUT = "PRODUCTION_OUTPUT"
    SHIPMENT = "SHIPMENT"
    TRANSFER_OUT = "TRANSFER_OUT"
    TRANSFER_IN = "TRANSFER_IN"
    ADJUSTMENT = "ADJUSTMENT"
    REVERSAL = "REVERSAL"


MOVEMENT_TYPE_RU = {
    "OPENING": "Ввод остатков",
    "RECEIPT": "Поступление",
    "PRODUCTION_CONSUMPTION": "Списание в производство",
    "PRODUCTION_OUTPUT": "Выпуск продукции",
    "SHIPMENT": "Отгрузка",
    "TRANSFER_OUT": "Перемещение (расход)",
    "TRANSFER_IN": "Перемещение (приход)",
    "ADJUSTMENT": "Инвентаризация",
    "REVERSAL": "Сторно",
}


class TaskStatus(str, Enum):
    NEW = "NEW"
    READY = "READY"
    IN_WORK = "IN_WORK"
    RELEASED = "RELEASED"
    SHIPPED = "SHIPPED"
    CANCELLED = "CANCELLED"


TASK_STATUS_RU = {
    "NEW": "Новое",
    "READY": "Готово к производству",
    "IN_WORK": "В работе",
    "RELEASED": "Выпущено",
    "SHIPPED": "Отгружено",
    "CANCELLED": "Отменено",
}


class DocType:
    """Типы документов: нумерация, привязка движений (stock_movements.doc_type)."""

    RECEIPT = "RECEIPT"
    PRODUCTION = "PRODUCTION"
    SHIPMENT = "SHIPMENT"
    TRANSFER = "TRANSFER"
    ADJUSTMENT = "ADJUSTMENT"
    TASK = "TASK"
    OPENING = "OPENING"
