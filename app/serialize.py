"""Форматирование значений для JSON API (spec.md §8: Decimal без float).

Числа в API передаются строками: деньги — 2 знака, средняя себестоимость —
4 знака, количества — без хвостовых нулей.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

MONEY_QUANT = Decimal("0.01")
COST_QUANT = Decimal("0.0001")


def dec_money(value) -> str:
    """220 → «220.00»."""
    if value is None:
        return "0.00"
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(d.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), "f")


def dec_cost(value) -> str:
    """220 → «220.0000»."""
    if value is None:
        return "0.0000"
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(d.quantize(COST_QUANT, rounding=ROUND_HALF_UP), "f")


def dec_qty(value) -> str:
    """40.000 → «40»; 2.500 → «2.5» (десятичная точка в API)."""
    if value is None:
        return "0"
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(d.normalize(), "f")
