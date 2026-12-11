"""Разбор HTML-форм в данные для сервисов (страницы, spec.md §11.3).

Сервисы принимают объекты с атрибутами схем pydantic (data.lines, data.qty…).
Формы отдают строки: числа с запятой нормализуем к точке; некорректные
значения превращаем в AppError с русским текстом — обработчик main.py
сам покажет flash-плашку и вернёт пользователя назад.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from fastapi import Request

from ..errors import validation


def parse_decimal_str(value, field_ru: str = "число") -> str:
    """«2,5» → «2.5»; пусто → «0». Нечисло → AppError (422)."""
    s = str(value if value is not None else "").strip().replace(" ", "").replace(",", ".")
    if not s:
        return "0"
    try:
        Decimal(s)
    except InvalidOperation:
        raise validation(f"Некорректное значение поля «{field_ru}»: «{value}».")
    return s


def parse_int(value) -> int | None:
    s = str(value).strip() if value is not None else ""
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        raise validation(f"Некорректное значение поля: «{value}».")


def parse_date(value, field_ru: str = "дата") -> date | None:
    s = str(value).strip() if value is not None else ""
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise validation(f"Некорректное значение поля «{field_ru}»: «{value}».")


def form_lines(form, *, material_field: str = "material_id") -> list[SimpleNamespace]:
    """Строки табличной части: параллельные списки material_id/qty/price.

    Строки с незаполненным материалом пропускаются (пустые строки таблицы).
    """
    lines: list[SimpleNamespace] = []
    for mid, qty_, price_ in zip(
        form.getlist(material_field), form.getlist("qty"), form.getlist("price")
    ):
        material_id = parse_int(mid)
        if material_id is None:
            continue
        lines.append(
            SimpleNamespace(
                material_id=material_id,
                qty=parse_decimal_str(qty_, "количество"),
                price=parse_decimal_str(price_, "цена"),
            )
        )
    return lines


async def form_of(request: Request):
    """Форма запроса (csrf_check уже распарсил body — Starlette кэширует)."""
    return await request.form()
