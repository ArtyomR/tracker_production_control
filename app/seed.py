"""Тестовые данные демо (spec.md §12) и сброс (FR-45).

Стартовые остатки создаются движениями OPENING (§12.4) — не документ
поступления, в историю закупок не попадают.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit as audit_svc
from . import db as _db
from .models import (
    Base,
    CompanySettings,
    Counterparty,
    DocumentSequence,
    Nomenclature,
    ProductionTask,
    Specification,
    SpecificationItem,
    StockBalance,
    StockMovement,
    StockRule,
    User,
    Warehouse,
)
from .types import (
    DocType,
    MovementType,
    NomenclatureType,
    Role,
    TaskStatus,
    WarehouseType,
    utcnow,
)


def seed_demo(db: Session) -> None:
    """Создать демо-данные §12. Ожидает пустую БД (create_all выполнен)."""
    # 12.1 Организация и склады
    db.add(
        CompanySettings(
            id=1,
            name="ООО «Мебель-Про»",
            inn="7700000000",
            kpp="770001001",
            address="г. Москва, ул. Примерная, 1",
            phone="+7 495 000-00-00",
            logo_url=None,
            director_name="Соколов Андрей",
            chief_accountant_name="Администратор",
        )
    )
    # 12.6 Пользователи (пароли в демо не используются, FR-07) — раньше движений,
    # чтобы OPENING сослался на admin.
    db.add_all(
        [
            User(login="admin", full_name="Администратор", role=Role.ADMIN.value),
            User(login="purchaser", full_name="Иванов Пётр", role=Role.PURCHASER.value),
            User(login="storekeeper", full_name="Смирнова Анна", role=Role.STOREKEEPER.value),
            User(login="production", full_name="Кузнецов Илья", role=Role.PRODUCTION.value),
            User(login="sales", full_name="Орлова Мария", role=Role.SALES.value),
            User(login="director", full_name="Соколов Андрей", role=Role.DIRECTOR.value),
        ]
    )
    db.flush()

    wh_materials = Warehouse(name="Склад материалов", type=WarehouseType.MATERIALS.value)
    wh_workshop = Warehouse(name="Производственный цех", type=WarehouseType.WORKSHOP.value)
    wh_finished = Warehouse(name="Склад готовой продукции", type=WarehouseType.FINISHED.value)
    db.add_all([wh_materials, wh_workshop, wh_finished])
    db.flush()

    # 12.2 Номенклатура
    countertop = Nomenclature(name="Столешница", sku="MAT-001", type=NomenclatureType.MATERIAL.value, unit="шт")
    leg = Nomenclature(name="Ножка", sku="MAT-002", type=NomenclatureType.MATERIAL.value, unit="шт")
    screw = Nomenclature(name="Шуруп", sku="MAT-003", type=NomenclatureType.MATERIAL.value, unit="шт")
    table = Nomenclature(name="Стол офисный", sku="PRD-001", type=NomenclatureType.PRODUCT.value, unit="шт")
    db.add_all([countertop, leg, screw, table])
    db.flush()

    # 12.4 Минимальные остатки (FR-06) и стартовые остатки через OPENING
    db.add_all(
        [
            StockRule(nomenclature_id=countertop.id, warehouse_id=wh_materials.id, min_qty=10),
            StockRule(nomenclature_id=leg.id, warehouse_id=wh_materials.id, min_qty=40),
            StockRule(nomenclature_id=screw.id, warehouse_id=wh_materials.id, min_qty=100),
            StockRule(nomenclature_id=table.id, warehouse_id=wh_finished.id, min_qty=0),
        ]
    )

    admin = db.scalars(select(User).where(User.login == "admin")).first()

    openings = [
        (wh_materials, countertop, 10, 1200),
        (wh_materials, leg, 30, 200),
        (wh_materials, screw, 100, 2),
        (wh_finished, table, 0, 0),
    ]
    for wh, nom, qty, cost in openings:
        db.add(
            StockBalance(
                warehouse_id=wh.id,
                nomenclature_id=nom.id,
                qty=qty,
                avg_cost=cost,
                version=1,
            )
        )
        if qty == 0:
            continue  # нулевой остаток ГП: движение без смысла (§12.4)
        db.add(
            StockMovement(
                movement_type=MovementType.OPENING.value,
                doc_type=DocType.OPENING,
                doc_id=None,
                doc_line_id=None,
                warehouse_id=wh.id,
                nomenclature_id=nom.id,
                qty_delta=qty,
                unit_cost=cost,
                total_cost=qty * cost,
                reversal_of_id=None,
                created_at=utcnow(),
                created_by=admin.id if admin else 1,
            )
        )

    # 12.3 Спецификация «Стол офисный», версия 1, активна
    spec = Specification(
        product_id=table.id,
        name="Стол офисный",
        version=1,
        status="ACTIVE",
        created_at=utcnow(),
    )
    db.add(spec)
    db.flush()
    db.add_all(
        [
            SpecificationItem(specification_id=spec.id, material_id=countertop.id, qty_per_unit=1),
            SpecificationItem(specification_id=spec.id, material_id=leg.id, qty_per_unit=4),
            SpecificationItem(specification_id=spec.id, material_id=screw.id, qty_per_unit=10),
        ]
    )

    # 12.5 Контрагенты
    db.add_all(
        [
            Counterparty(name="ООО «Дерево»", inn="7700000001", is_supplier=True, is_customer=False),
            Counterparty(name="ООО «Фурнитура»", inn="7700000002", is_supplier=True, is_customer=False),
            Counterparty(name="ООО «Офис-Стиль»", inn="7700000003", is_supplier=False, is_customer=True),
        ]
    )
    db.flush()

    # 12.7 Производственные задания для канбана
    assignee = db.scalars(select(User).where(User.login == "production")).first()
    tasks = [
        ("T-0001", table, spec, 10, date(2026, 12, 15), TaskStatus.NEW.value),
        ("T-0002", table, spec, 12, date(2026, 12, 16), TaskStatus.NEW.value),
        ("T-0003", table, spec, 5, date(2026, 12, 17), TaskStatus.READY.value),
    ]
    for number, product, specification, qty, due, status in tasks:
        db.add(
            ProductionTask(
                number=number,
                product_id=product.id,
                specification_id=specification.id,
                qty=qty,
                due_date=due,
                status=status,
                assignee_id=assignee.id if assignee else None,
                created_at=utcnow(),
            )
        )
    # Номера T-0001..T-0003 заняты seed-значениями — инициализируем счётчик,
    # чтобы первый созданный через нумерацию runner получил T-0004 (BR-13).
    db.add(DocumentSequence(doc_type="TASK", year=0, last_number=3))
    db.flush()


def auto_seed_if_empty(db: Session) -> bool:
    """Seeded при старте, если БД пуста (spec.md §16.4)."""
    has_users = db.scalars(select(User.id).limit(1)).first() is not None
    if not has_users:
        seed_demo(db)
        return True
    return False


def reset_demo(db: Session) -> None:
    """Сброс демо: пересоздание схемы и тестовых данных (FR-45).

    Перед DDL завершаем транзакцию запроса (иначе BEGIN IMMEDIATE держит
    блокировку записи и DROP падает). DROP выполняется на raw-соединении
    с foreign_keys=OFF: SQLite с включенными FK выполняет неявный DELETE
    при DROP TABLE и падает на ссылочной целостности.
    """
    db.commit()
    raw = _db.engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys=OFF")
        # FK отключены — порядок не важен; sorted_tables здесь падает с warning
        # из-за цикла productions <-> production_tasks <-> shipments.
        for table in Base.metadata.tables.values():
            cur.execute(f'DROP TABLE IF EXISTS "{table.name}"')
        raw.commit()
        cur.execute("PRAGMA foreign_keys=ON")
        raw.commit()
    finally:
        raw.rollback() if raw.in_transaction else None  # noqa: S101
        raw.close()
    Base.metadata.create_all(bind=_db.engine)
    seed_demo(db)
    db.flush()
    audit_svc.log_action(
        db, user_id=None, action="DEMO_RESET", entity_type="system", entity_id=None
    )


def main() -> None:
    """CLI сида/сброса демо (spec.md §20.3): python -m app.seed [reset]."""
    import sys

    from . import db as _dbmod

    _dbmod.init_engine()
    _dbmod.init_db()
    with _dbmod.SessionLocal() as session:
        if "reset" in sys.argv[1:]:
            reset_demo(session)
            session.commit()
            print("Демо сброшено к исходным тестовым данным (spec.md §12).")
        else:
            if auto_seed_if_empty(session):
                session.commit()
                print("База была пуста — загружены тестовые данные (spec.md §12).")
            else:
                print("База уже содержит данные; для сброса: python -m app.seed reset")


if __name__ == "__main__":
    main()
