"""Единая ошибка приложения и фабрики текстов ошибок (spec.md §7.1, §10.6)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass
class AppError(Exception):
    code: str
    message: str
    http_status: int = 422
    details: Any = None


def num_str(value: Decimal | int | str) -> str:
    """«30», «2,5» — без хвостовых нулей, десятичная запятая (тексты ошибок)."""
    d = value if isinstance(value, Decimal) else Decimal(value)
    d = d.normalize()
    if d == 0:
        d = abs(d)  # Decimal("-0.000").normalize() даёт «-0»
    return format(d, "f").replace(".", ",")


def insufficient_stock(items: list[dict]) -> AppError:
    """items: [{nomenclature, warehouse, available, required, unit}] — все дефицитные позиции сразу."""
    parts = [
        "Недостаточно «{n}». Остаток: {a} {u}, требуется: {r} {u} (склад «{w}»).".format(
            n=i["nomenclature"],
            a=num_str(i["available"]),
            r=num_str(i["required"]),
            u=i["unit"],
            w=i["warehouse"],
        )
        for i in items
    ]
    return AppError("INSUFFICIENT_STOCK", "; ".join(parts), 409, items)


def unpost_would_negative(items: list[dict]) -> AppError:
    """BR-07: items от stock_engine._shortage_items (available/required — строки).
    result = текущий остаток − количество, считается здесь и попадает в details."""
    parts = []
    details = []
    for i in items:
        current = Decimal(i["available"])
        required = Decimal(i["required"])
        result = current - required
        parts.append(
            "Нельзя отменить проведение: остаток «{n}» на складе «{w}» станет "
            "отрицательным ({c} − {q} = {res} {u}).".format(
                n=i["nomenclature"],
                w=i["warehouse"],
                c=num_str(current),
                q=num_str(required),
                res=num_str(result),
                u=i["unit"],
            )
        )
        details.append(
            {
                "nomenclature": i["nomenclature"],
                "warehouse": i["warehouse"],
                "available": i["available"],
                "required": i["required"],
                "result": format(result.normalize(), "f"),
                "unit": i["unit"],
            }
        )
    return AppError("UNPOST_WOULD_NEGATIVE", "; ".join(parts), 409, details)


def negative_qty() -> AppError:
    return AppError("NEGATIVE_QTY", "Количество должно быть больше нуля.", 422)


def required_field(field_ru: str) -> AppError:
    return AppError("REQUIRED_FIELD", f"Укажите {field_ru}.", 422)


def immutable_document() -> AppError:
    return AppError(
        "IMMUTABLE_DOCUMENT",
        "Документ проведён. Редактирование и удаление запрещены. "
        "Отмена проведения доступна только администратору.",
        409,
    )


def forbidden() -> AppError:
    return AppError("FORBIDDEN", "Недостаточно прав для выполнения операции.", 403)


def duplicate_line(name: str) -> AppError:
    return AppError(
        "DUPLICATE_LINE", f"Номенклатура «{name}» указана в документе более одного раза.", 422
    )


def warehouse_type(name: str) -> AppError:
    return AppError("WAREHOUSE_TYPE", f"Склад «{name}» не подходит для этой операции.", 422)


def doc_status(status_ru: str) -> AppError:
    return AppError("DOC_STATUS", f"Операция недоступна для документа в статусе «{status_ru}».", 409)


def concurrent_update() -> AppError:
    return AppError(
        "CONCURRENT_UPDATE", "Документ изменён другим пользователем. Обновите страницу.", 409
    )


def not_found(what: str = "Объект") -> AppError:
    return AppError("NOT_FOUND", f"{what} не найден.", 404)


def not_authenticated() -> AppError:
    return AppError("NOT_AUTHENTICATED", "Сеанс не активен. Выберите роль на экране входа.", 401)


def validation(message: str) -> AppError:
    return AppError("VALIDATION_ERROR", message, 422)
