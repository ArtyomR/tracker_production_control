"""Канбан производственных заданий (spec.md FR-34..FR-38, §12.7).

Переходы (FR-36):
  NEW → READY      проверка сырья (409 при дефиците, карточка остаётся)
  READY → IN_WORK  создаёт черновик выпуска, связанный с заданием
  IN_WORK → RELEASED  проводит связанный выпуск
  RELEASED → SHIPPED  только когда отгружено ≥ qty задания (частичная отгрузка
                      остаётся в «Выпущено» с отметкой «отгружено 8 из 10»)
  * → CANCELLED    отдельный фильтр, не колонка.

Индикатор сырья («Дефицит сырья») — только для заданий, которые ещё не выпущены:
после проведения выпуска материалы списаны, и остаток склада к карточке не относится.
Отгружено считается по проведенным отгрузкам — и созданным из карточки, и
оформленным продажником в своём разделе (без привязки к заданию).
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..auth.permissions import has_cap
from ..errors import (
    doc_status,
    forbidden,
    insufficient_stock,
    negative_qty,
    not_found,
    validation,
)
from ..models import (
    Nomenclature,
    Production,
    ProductionTask,
    Shipment,
    ShipmentLine,
    Specification,
    User,
    Warehouse,
)
from ..numbering import next_number
from ..serialize import dec_qty
from ..types import (
    DocStatus,
    DocType,
    SpecStatus,
    TaskStatus,
    TASK_STATUS_RU,
    WarehouseType,
    utcnow,
)
from . import service as production_service
from .schemas import ProductionCreate, TaskCreate

_TRANSITION_CAPS = {
    (TaskStatus.NEW, TaskStatus.READY): "task.transition.ready",
    (TaskStatus.READY, TaskStatus.IN_WORK): "task.transition.in_work",
    (TaskStatus.IN_WORK, TaskStatus.RELEASED): "task.transition.release",
    (TaskStatus.RELEASED, TaskStatus.SHIPPED): "task.transition.shipped",
    (TaskStatus.NEW, TaskStatus.CANCELLED): "task.transition.cancel",
    (TaskStatus.READY, TaskStatus.CANCELLED): "task.transition.cancel",
    (TaskStatus.IN_WORK, TaskStatus.CANCELLED): "task.transition.cancel",
}

STATUS_ORDER = [
    TaskStatus.NEW.value,
    TaskStatus.READY.value,
    TaskStatus.IN_WORK.value,
    TaskStatus.RELEASED.value,
    TaskStatus.SHIPPED.value,
]

# Статусы, в которых задание ещё не выпущено: сырье для него не списано,
# дефицит актуален (после выпуска — уже нет).
_PENDING_STATUSES = frozenset({
    TaskStatus.NEW.value,
    TaskStatus.READY.value,
    TaskStatus.IN_WORK.value,
})

# Задания, к которым относятся отгрузки: продукция по ним выпущена.
_SHIPPABLE_STATUSES = (TaskStatus.RELEASED.value, TaskStatus.SHIPPED.value)


def get_task(db: Session, task_id: int) -> ProductionTask:
    task = db.get(ProductionTask, task_id)
    if task is None:
        raise not_found("Задание")
    return task


def shipped_map(db: Session, product_ids: Iterable[int] | None = None) -> dict[int, Decimal]:
    """task_id → отгружено по проведенным отгрузкам (отметка «отгружено 8 из 10»).

    Отгрузка с привязкой (создана из карточки: shipment.task_id) относится к своему
    заданию. Отгрузка без привязки — продажник оформил её в своём разделе (§13
    шаг 3) — относится к выпущенным заданиям того же продукта по порядку сроков:
    раннее задание закрывается первым, одна отгрузка не считается дважды.
    """
    stmt = (
        select(ShipmentLine.product_id, ShipmentLine.qty, Shipment.task_id)
        .join(Shipment, Shipment.id == ShipmentLine.shipment_id)
        .where(Shipment.status == DocStatus.POSTED.value)
        .order_by(Shipment.posted_at, Shipment.id, ShipmentLine.id)
    )
    if product_ids is not None:
        stmt = stmt.where(ShipmentLine.product_id.in_(set(product_ids)))
    shipped: dict[int, Decimal] = defaultdict(Decimal)
    unlinked: list[tuple[int, Decimal]] = []  # (product_id, qty) в порядке проведения
    for product_id, qty, task_id in db.execute(stmt).all():
        if task_id is None:
            unlinked.append((product_id, qty))
        else:
            shipped[task_id] += qty

    queue: dict[int, list[ProductionTask]] = defaultdict(list)
    if unlinked:
        for task in db.scalars(
            select(ProductionTask)
            .where(
                ProductionTask.product_id.in_({p for p, _ in unlinked}),
                ProductionTask.status.in_(_SHIPPABLE_STATUSES),
            )
            # по сроку, без срока — в конце (IS NULL: 0 раньше 1)
            .order_by(ProductionTask.due_date.is_(None), ProductionTask.due_date, ProductionTask.id)
        ).all():
            queue[task.product_id].append(task)
    for product_id, qty in unlinked:
        left = qty
        for task in queue.get(product_id, []):
            need = task.qty - shipped[task.id]
            if need <= 0:
                continue
            take = need if need < left else left
            shipped[task.id] += take
            left -= take
            if left <= 0:
                break
    return dict(shipped)


def shipped_qty(db: Session, task_id: int) -> Decimal:
    """Отгружено по заданию — см. shipped_map."""
    task = db.get(ProductionTask, task_id)
    if task is None:
        return Decimal(0)
    return shipped_map(db, [task.product_id]).get(task.id, Decimal(0))


def sync_shipped_tasks(db: Session, product_ids: Iterable[int]) -> None:
    """Статусы заданий после проведения/отмены отгрузки (FR-36): полностью
    отгруженное задание в «Выпущено» → «Отгружено»; переставшее быть полностью
    отгруженным — назад в «Выпущено»."""
    product_ids = set(product_ids)
    if not product_ids:
        return
    shipped = shipped_map(db, product_ids)
    for task in db.scalars(
        select(ProductionTask).where(
            ProductionTask.product_id.in_(product_ids),
            ProductionTask.status.in_(_SHIPPABLE_STATUSES),
        )
    ).all():
        full = shipped.get(task.id, Decimal(0)) >= task.qty
        if full and task.status == TaskStatus.RELEASED.value:
            task.status = TaskStatus.SHIPPED.value
        elif not full and task.status == TaskStatus.SHIPPED.value:
            task.status = TaskStatus.RELEASED.value


def _shortage_info(db: Session, task: ProductionTask) -> tuple[bool, str | None, list[dict]]:
    """(доступно ли сырье, краткое описание дефицита, items для 409)."""
    spec = db.get(Specification, task.specification_id)
    wh = db.scalars(
        select(Warehouse).where(Warehouse.type == WarehouseType.MATERIALS.value)
    ).first()
    if spec is None or wh is None:
        return True, None, []
    rows = production_service.requirements(db, spec, task.qty, wh.id)
    shortages = [r for r in rows if r["shortage"] > 0]
    if not shortages:
        return True, None, []
    summary = "; ".join(
        f"{r['name']}: нужно {format(r['required_qty'].normalize(), 'f')}, "
        f"есть {format(r['stock'].normalize(), 'f')}"
        for r in shortages
    )
    items = [
        {
            "nomenclature": r["name"],
            "warehouse": wh.name,
            "available": dec_qty(r["stock"]),
            "required": dec_qty(r["required_qty"]),
            "unit": r["unit"],
        }
        for r in shortages
    ]
    return False, summary, items


def _check_raw_materials(db: Session, task: ProductionTask) -> None:
    """NEW → READY: жесткий контроль сырья (FR-36, FR-37)."""
    available, _summary, items = _shortage_info(db, task)
    if not available:
        raise insufficient_stock(items)


def task_out(
    db: Session, task: ProductionTask, *, user: User, shipped: Decimal | None = None
) -> dict:
    """Карточка задания; shipped — уже посчитанное количество (доска считает один раз)."""
    product = db.get(Nomenclature, task.product_id)
    if task.status in _PENDING_STATUSES:
        available, summary, _ = _shortage_info(db, task)
    else:
        # Выпуск проведён (или задание отменено): сырье к заданию больше не относится,
        # available = None — индикатор не показывается.
        available, summary = None, None
    if shipped is None:
        shipped = shipped_map(db, [task.product_id]).get(task.id, Decimal(0))
    assignee = db.get(User, task.assignee_id) if task.assignee_id else None
    return {
        "id": task.id,
        "number": task.number,
        "product_id": task.product_id,
        "product_name": product.name if product else None,
        "specification_id": task.specification_id,
        "qty": dec_qty(task.qty),
        "unit": product.unit if product else "шт",
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "status": task.status,
        "assignee_id": task.assignee_id,
        "assignee_name": assignee.full_name if assignee else None,
        "production_id": task.production_id,
        "shipped_qty": dec_qty(shipped),
        "shipped_full": shipped >= task.qty,
        "qty_to_ship": dec_qty(max(Decimal(0), task.qty - shipped)),
        "available": available,
        "shortage_summary": summary,
    }


def board(db: Session, *, user: User, include_cancelled: bool = False) -> dict:
    """Доска: 5 колонок (FR-35); CANCELLED — отдельный фильтр."""
    tasks = db.scalars(select(ProductionTask).order_by(ProductionTask.id)).all()
    shipped = shipped_map(db)
    columns = []
    for status in STATUS_ORDER:
        cards = [
            task_out(db, t, user=user, shipped=shipped.get(t.id, Decimal(0)))
            for t in tasks if t.status == status
        ]
        columns.append({"status": status, "title": TASK_STATUS_RU[status], "tasks": cards})
    cancelled = []
    if include_cancelled:
        cancelled = [
            task_out(db, t, user=user, shipped=shipped.get(t.id, Decimal(0)))
            for t in tasks
            if t.status == TaskStatus.CANCELLED.value
        ]
    return {"columns": columns, "cancelled": cancelled}


def allowed_transitions(task: ProductionTask, role: str) -> list[str]:
    """Возможные переходы для карточки (для UI и проверок)."""
    result = []
    for (from_status, to_status), cap in _TRANSITION_CAPS.items():
        if task.status == from_status.value and has_cap(role, cap):
            # именно .value: enum в шаблоне рендерится как «TaskStatus.IN_WORK» (422)
            result.append(to_status.value)
    return result


def create_task(db: Session, data: TaskCreate, *, user: User) -> ProductionTask:
    product = db.get(Nomenclature, data.product_id)
    if product is None:
        raise not_found("Номенклатура")
    if product.type != "PRODUCT":
        raise validation("Задание создаётся для готовой продукции.")
    qty = Decimal(data.qty)
    if qty <= 0:
        raise negative_qty()
    spec = production_service.get_specification(db, data.specification_id)
    if spec.product_id != product.id:
        raise validation("Спецификация не соответствует продукту задания.")
    if spec.status != SpecStatus.ACTIVE.value:
        raise validation("Спецификация не активна.")
    assignee_id = user.id
    if data.assignee_id:
        assignee = db.get(User, data.assignee_id)
        if assignee is None or not assignee.is_active:
            raise validation("Исполнитель не найден или заблокирован.")
        assignee_id = data.assignee_id
    task = ProductionTask(
        number=next_number(db, DocType.TASK),
        product_id=product.id,
        specification_id=spec.id,
        qty=qty,
        due_date=data.due_date,
        status=TaskStatus.NEW.value,
        assignee_id=assignee_id,
        created_at=utcnow(),
    )
    db.add(task)
    db.flush()
    log_action(
        db, user_id=user.id, action="TASK_CREATE", entity_type="task",
        entity_id=task.id, details={"number": task.number, "qty": dec_qty(task.qty)},
    )
    return task


def _default_warehouses(db: Session) -> tuple[int, int]:
    source = db.scalars(
        select(Warehouse).where(Warehouse.type == WarehouseType.MATERIALS.value)
    ).first()
    target = db.scalars(
        select(Warehouse).where(Warehouse.type == WarehouseType.FINISHED.value)
    ).first()
    if source is None or target is None:
        raise validation("Не настроены склады материалов/готовой продукции.")
    return source.id, target.id


def transition(db: Session, task_id: int, to_status: str, *, user: User) -> dict:
    task = get_task(db, task_id)
    try:
        target = TaskStatus(to_status)
    except ValueError:
        raise validation("Неизвестный статус задания.")
    cap = _TRANSITION_CAPS.get((TaskStatus(task.status), target))
    if cap is None:
        raise doc_status(TASK_STATUS_RU.get(task.status, task.status))
    if not has_cap(user.role, cap):
        raise forbidden()

    if target == TaskStatus.READY:
        _check_raw_materials(db, task)
        task.status = TaskStatus.READY.value

    elif target == TaskStatus.IN_WORK:
        # создаём черновик выпуска (FR-36); если черновик уже есть — используем его
        if task.production_id:
            existing = db.get(Production, task.production_id)
            if existing is not None and existing.status == DocStatus.DRAFT.value:
                task.status = TaskStatus.IN_WORK.value
                log_action(
                    db, user_id=user.id, action="TASK_TRANSITION", entity_type="task",
                    entity_id=task.id,
                    details={"to": "IN_WORK", "production": existing.number},
                )
                return {**task_out(db, task, user=user), "production_number": existing.number}
        source_id, target_id = _default_warehouses(db)
        draft_data = ProductionCreate(
            specification_id=task.specification_id,
            qty=dec_qty(task.qty),
            source_warehouse_id=source_id,
            target_warehouse_id=target_id,
            comment=f"По заданию {task.number}",
        )
        production = production_service.create_production(db, draft_data, user=user)
        production.task_id = task.id
        task.production_id = production.id
        task.status = TaskStatus.IN_WORK.value
        log_action(
            db, user_id=user.id, action="TASK_TRANSITION", entity_type="task",
            entity_id=task.id,
            details={"to": "IN_WORK", "production": production.number},
        )
        return {**task_out(db, task, user=user), "production_number": production.number}

    elif target == TaskStatus.RELEASED:
        # проведение связанного выпуска (FR-36)
        if not task.production_id:
            raise validation("У задания нет связанного выпуска.")
        production = production_service.get_production(db, task.production_id)
        if production.status != DocStatus.POSTED.value:
            production_service.post_production(db, production.id, user=user)
        task.status = TaskStatus.RELEASED.value

    elif target == TaskStatus.SHIPPED:
        shipped = shipped_qty(db, task.id)
        if shipped < task.qty:
            raise doc_status(
                f"отгружено {dec_qty(shipped)} из {dec_qty(task.qty)} (частичная отгрузка)"
            )
        task.status = TaskStatus.SHIPPED.value

    elif target == TaskStatus.CANCELLED:
        if task.production_id:
            production = db.get(Production, task.production_id)
            if production is not None and production.status == DocStatus.POSTED.value:
                raise doc_status("есть проведенный выпуск — сначала отмените его проведение (админ)")
            if production is not None and production.status == DocStatus.DRAFT.value:
                production_service.cancel_production(db, production.id, user=user)
        task.status = TaskStatus.CANCELLED.value

    log_action(
        db, user_id=user.id, action="TASK_TRANSITION", entity_type="task",
        entity_id=task.id, details={"to": target.value},
    )
    return task_out(db, task, user=user)
