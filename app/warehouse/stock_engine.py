"""Складской движок: остатки, средняя себестоимость, применения движений.

Атомарность (BR-01/BR-02): все проверки и записи выполняются в одной
транзакции запроса (BEGIN IMMEDIATE). При нехватке собираются ВСЕ
дефицитные позиции (§7.1) и транзакция откатывается целиком.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from ..errors import AppError, insufficient_stock, num_str
from ..models import Nomenclature, StockBalance, StockMovement, Warehouse
from ..serialize import dec_qty
from ..types import MovementType, utcnow

AVG_QUANT = Decimal("0.0001")
MONEY_QUANT = Decimal("0.01")
ZERO = Decimal(0)


def quantize(value: Decimal, quantum: Decimal) -> Decimal:
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def recalc_avg_cost(
    old_qty: Decimal, old_avg: Decimal, in_qty: Decimal, in_unit_cost: Decimal
) -> Decimal:
    """Средневзвешенная средняя при приходе (spec.md §8.2), 4 знака, HALF_UP.

    Если старого остатка нет (qty_before = 0) — средняя равна цене прихода.
    """
    if in_qty <= 0:
        raise ValueError("recalc_avg_cost: in_qty должен быть > 0")
    if old_qty <= 0:
        return quantize(in_unit_cost, AVG_QUANT)
    new_qty = old_qty + in_qty
    total = old_qty * old_avg + in_qty * in_unit_cost
    return quantize(total / new_qty, AVG_QUANT)


@dataclass
class MovementDraft:
    """Черновик движения: qty_delta > 0 — приход, < 0 — расход.

    unit_cost: для прихода — цена смешения (обязательна); для расхода,
    если не задана, фиксируется текущая средняя склада на момент проведения.
    """

    warehouse_id: int
    nomenclature_id: int
    qty_delta: Decimal
    movement_type: MovementType | str
    unit_cost: Decimal | None = None
    doc_line_id: int | None = None
    reversal_of_id: int | None = None


def _shortage_items(db: Session, shortages: list[tuple[int, int, Decimal, Decimal]]) -> list[dict]:
    """[(warehouse_id, nomenclature_id, available, required)] → items §10.6.

    Количества сериализуются строками (Decimal не проходит json.dumps).
    """
    nomen_ids = {n for _, n, _, _ in shortages}
    wh_ids = {w for w, _, _, _ in shortages}
    nomens = {
        n.id: n
        for n in db.scalars(select(Nomenclature).where(Nomenclature.id.in_(nomen_ids))).all()
    }
    whs = {
        w.id: w for w in db.scalars(select(Warehouse).where(Warehouse.id.in_(wh_ids))).all()
    }
    items = []
    for wh_id, nom_id, available, required in shortages:
        nomen = nomens.get(nom_id)
        wh = whs.get(wh_id)
        items.append(
            {
                "nomenclature": nomen.name if nomen else f"#{nom_id}",
                "warehouse": wh.name if wh else f"#{wh_id}",
                "available": dec_qty(available),
                "required": dec_qty(required),
                "unit": nomen.unit if nomen else "шт",
            }
        )
    return items


def apply_movements(
    db: Session,
    *,
    doc_type: str,
    doc_id: int | None,
    created_by: int,
    drafts: Iterable[MovementDraft],
    shortage_error_builder: Callable[[list[dict]], AppError] = insufficient_stock,
) -> list[StockMovement]:
    """Применить движения с контролем неотрицательности остатков.

    1) суммирует дельты по парам «склад+номенклатура» и собирает ВСЕ дефициты;
    2) при нехватке — исключение (транзакция откатится вызывающим кодом);
    3) приход пересчитывает среднюю (§8.2), расход фиксирует текущую среднюю;
    4) создаёт движения, обновляет остатки (version += 1).
    """
    drafts = list(drafts)
    deltas: dict[tuple[int, int], Decimal] = defaultdict(lambda: ZERO)
    for d in drafts:
        deltas[(d.warehouse_id, d.nomenclature_id)] += d.qty_delta

    # Предварительная проверка по всем парам сразу (BR-02: либо все строки, либо ни одной).
    balances: dict[tuple[int, int], StockBalance] = {}
    shortages: list[tuple[int, int, Decimal, Decimal]] = []
    for (wh_id, nom_id), delta in deltas.items():
        b = db.scalars(
            select(StockBalance).where(
                StockBalance.warehouse_id == wh_id, StockBalance.nomenclature_id == nom_id
            )
        ).first()
        if b is None:
            b = StockBalance(warehouse_id=wh_id, nomenclature_id=nom_id, qty=0, avg_cost=0, version=1)
            balances[(wh_id, nom_id)] = b
        else:
            balances[(wh_id, nom_id)] = b
        if delta < 0 and b.qty + delta < 0:
            shortages.append((wh_id, nom_id, b.qty, -delta))
    if shortages:
        raise shortage_error_builder(_shortage_items(db, shortages))

    movements: list[StockMovement] = []
    for d in drafts:
        key = (d.warehouse_id, d.nomenclature_id)
        b = balances[key]
        delta = d.qty_delta
        new_qty = b.qty + delta
        if new_qty < 0:  # защитная проверка (нормальный путь отфильтрован выше)
            raise insufficient_stock(_shortage_items(db, [(key[0], key[1], b.qty, -delta)]))
        if delta > 0:
            if d.unit_cost is None:
                raise ValueError("Для приходного движения требуется unit_cost")
            unit_cost = quantize(d.unit_cost, AVG_QUANT)
            b.avg_cost = recalc_avg_cost(b.qty, b.avg_cost, delta, unit_cost)
        else:
            unit_cost = quantize(d.unit_cost, AVG_QUANT) if d.unit_cost is not None else b.avg_cost
        b.qty = new_qty
        b.version += 1
        db.add(b)
        movement = StockMovement(
            movement_type=d.movement_type.value
            if isinstance(d.movement_type, MovementType)
            else d.movement_type,
            doc_type=doc_type,
            doc_id=doc_id,
            doc_line_id=d.doc_line_id,
            warehouse_id=d.warehouse_id,
            nomenclature_id=d.nomenclature_id,
            qty_delta=delta,
            unit_cost=unit_cost,
            total_cost=quantize(abs(delta) * unit_cost, MONEY_QUANT),
            reversal_of_id=d.reversal_of_id,
            created_at=utcnow(),
            created_by=created_by,
        )
        db.add(movement)
        movements.append(movement)
    db.flush()
    return movements


def reverse_movements(db: Session, doc_type: str, doc_id: int) -> list[MovementDraft]:
    """Обратные движения для отмены проведения (spec.md FR-44, A-09).

    Исходные движения сохраняются; создаются зеркальные с REVERSAL/reversal_of_id.
    Берутся только движения, у которых ещё НЕТ реверса: после цикла
    post → unpost → повторный post повторная отмена не должна удвоить обратные
    движения — каждая партия проведения отменяется ровно один раз.
    """
    reversal_alias = aliased(StockMovement)
    already_reversed = select(reversal_alias.id).where(
        reversal_alias.reversal_of_id == StockMovement.id
    ).exists()
    movs = (
        db.scalars(
            select(StockMovement).where(
                StockMovement.doc_type == doc_type,
                StockMovement.doc_id == doc_id,
                StockMovement.reversal_of_id.is_(None),
                ~already_reversed,
            )
        )
        .unique()
        .all()
    )
    return [
        MovementDraft(
            warehouse_id=m.warehouse_id,
            nomenclature_id=m.nomenclature_id,
            qty_delta=-m.qty_delta,
            movement_type=MovementType.REVERSAL,
            unit_cost=m.unit_cost,
            doc_line_id=m.doc_line_id,
            reversal_of_id=m.id,
        )
        for m in movs
    ]


def balances_match_movements(db: Session) -> list[str]:
    """Инвариант §9.3/§14: остаток = сумма движений по каждой паре. Возвращает расхождения."""
    from sqlalchemy import func

    rows = db.execute(
        select(
            StockBalance.warehouse_id,
            StockBalance.nomenclature_id,
            StockBalance.qty,
        )
    ).all()
    sums = db.execute(
        select(
            StockMovement.warehouse_id,
            StockMovement.nomenclature_id,
            func.sum(StockMovement.qty_delta),
        ).group_by(StockMovement.warehouse_id, StockMovement.nomenclature_id)
    ).all()
    sum_map = {(w, n): s for w, n, s in sums}
    mismatches = []
    for wh, nom, qty in rows:
        total = sum_map.get((wh, nom))
        total = ZERO if total is None else total
        if qty != total:
            mismatches.append(f"склад={wh} номенклатура={nom}: остаток {num_str(qty)} ≠ сумма движений {num_str(total)}")
    return mismatches
