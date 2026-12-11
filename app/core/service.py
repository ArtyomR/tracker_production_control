"""Сервисы справочников ядра: номенклатура, контрагенты, склады,
пользователи, минимальные остатки, настройки (spec.md FR-01..FR-07).

Право «чтение справочника» ≠ «редактирование»: scope по ролям проверяется
в сервисах поверх capability-проверок зависимостей (BR-08).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..audit import log_action
from ..auth.permissions import caps_of
from ..errors import (
    AppError,
    forbidden,
    not_found,
    required_field,
    validation,
)
from ..models import (
    AdjustmentLine,
    CompanySettings,
    Counterparty,
    Nomenclature,
    ProductionMaterialLine,
    ProductionTask,
    ReceiptLine,
    ShipmentLine,
    SpecificationItem,
    StockMovement,
    StockRule,
    TransferLine,
    User,
    Warehouse,
)
from ..types import NomenclatureType, Role


# --- Номенклатура ------------------------------------------------------------

def _nomen_view_types(role: str) -> set[str]:
    caps = caps_of(role)
    types: set[str] = set()
    if "nomenclature.view.materials" in caps:
        types.add(NomenclatureType.MATERIAL.value)
    if "nomenclature.view.products" in caps:
        types.add(NomenclatureType.PRODUCT.value)
    return types


def _nomen_manage_types(role: str) -> set[str]:
    caps = caps_of(role)
    types: set[str] = set()
    if "nomenclature.manage.materials" in caps:
        types.add(NomenclatureType.MATERIAL.value)
    if "nomenclature.manage.products" in caps:
        types.add(NomenclatureType.PRODUCT.value)
    return types


def list_nomenclature(
    db: Session,
    *,
    user: User,
    type_: str | None,
    q: str | None,
    active: bool | None,
    context: str | None,
) -> list[Nomenclature]:
    allowed = _nomen_view_types(user.role)
    if type_ is not None:
        if type_ not in {NomenclatureType.MATERIAL.value, NomenclatureType.PRODUCT.value}:
            raise validation("Неизвестный тип номенклатуры.")
        if type_ not in allowed:
            raise forbidden()
        types = {type_}
    else:
        types = allowed
    stmt = select(Nomenclature).where(Nomenclature.type.in_(types))
    if active is not None:
        stmt = stmt.where(Nomenclature.is_active == active)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Nomenclature.name.ilike(like), Nomenclature.sku.ilike(like)))
    rows = db.scalars(stmt.order_by(Nomenclature.name)).all()
    if context == "options":
        return rows  # проекцию делает роутер
    return rows


def nomenclature_in_use(db: Session, nomenclature_id: int) -> bool:
    """Используется ли номенклатура в документах/движениях/спецификациях (FR-01, BR-25)."""
    checks = [
        select(StockMovement.id).where(StockMovement.nomenclature_id == nomenclature_id).limit(1),
        select(ReceiptLine.id).where(ReceiptLine.material_id == nomenclature_id).limit(1),
        select(ProductionMaterialLine.id)
        .where(ProductionMaterialLine.material_id == nomenclature_id)
        .limit(1),
        select(ShipmentLine.id).where(ShipmentLine.product_id == nomenclature_id).limit(1),
        select(TransferLine.id).where(TransferLine.nomenclature_id == nomenclature_id).limit(1),
        select(AdjustmentLine.id)
        .where(AdjustmentLine.nomenclature_id == nomenclature_id)
        .limit(1),
        select(SpecificationItem.id)
        .where(SpecificationItem.material_id == nomenclature_id)
        .limit(1),
        select(ProductionTask.id).where(ProductionTask.product_id == nomenclature_id).limit(1),
    ]
    return any(db.scalars(c).first() is not None for c in checks)


def create_nomenclature(db: Session, data, *, user: User) -> Nomenclature:
    if data.type not in _nomen_manage_types(user.role):
        raise forbidden()
    if not data.name.strip():
        raise required_field("наименование")
    if not data.sku.strip():
        raise required_field("артикул")
    dup = db.scalars(select(Nomenclature).where(Nomenclature.sku == data.sku)).first()
    if dup is not None:
        raise validation("Артикул уже используется.")
    nom = Nomenclature(
        name=data.name.strip(),
        sku=data.sku.strip(),
        type=data.type,
        unit=data.unit,
        photo_url=data.photo_url,
        is_active=data.is_active,
    )
    db.add(nom)
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_CREATE", entity_type="nomenclature",
        entity_id=nom.id, details={"name": nom.name, "sku": nom.sku, "type": nom.type},
    )
    return nom


def update_nomenclature(db: Session, nomenclature_id: int, data, *, user: User) -> Nomenclature:
    nom = db.get(Nomenclature, nomenclature_id)
    if nom is None:
        raise not_found("Номенклатура")
    manage = _nomen_manage_types(user.role)
    if nom.type not in manage:
        raise forbidden()
    if data.type is not None and data.type != nom.type:
        # FR-01/BR-25: тип меняет только админ (есть права на оба типа) и только
        # если номенклатура нигде не используется.
        if data.type not in manage or set(manage) != {NomenclatureType.MATERIAL.value, NomenclatureType.PRODUCT.value}:
            raise forbidden()
        if nomenclature_in_use(db, nom.id):
            raise AppError(
                "NOMENCLATURE_IN_USE",
                "Тип номенклатуры нельзя изменить: она используется в документах.",
                409,
            )
        nom.type = data.type
    if data.name is not None:
        if not data.name.strip():
            raise required_field("наименование")
        nom.name = data.name.strip()
    if data.sku is not None:
        if not data.sku.strip():
            raise required_field("артикул")
        dup = db.scalars(
            select(Nomenclature).where(Nomenclature.sku == data.sku, Nomenclature.id != nom.id)
        ).first()
        if dup is not None:
            raise validation("Артикул уже используется.")
        nom.sku = data.sku.strip()
    if data.unit is not None:
        nom.unit = data.unit
    if data.photo_url is not None:
        nom.photo_url = data.photo_url
    if data.is_active is not None:
        nom.is_active = data.is_active
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="nomenclature",
        entity_id=nom.id, details={"name": nom.name, "sku": nom.sku},
    )
    return nom


# --- Контрагенты -------------------------------------------------------------

def _cp_scope(role: str) -> set[str]:
    """Какие типы контрагентов роль видит/ведёт."""
    caps = caps_of(role)
    scope: set[str] = set()
    if "counterparties.view.suppliers" in caps:
        scope.add("SUPPLIER")
    if "counterparties.view.customers" in caps:
        scope.add("CUSTOMER")
    return scope


def _cp_row_matches(row: Counterparty, types: set[str]) -> bool:
    if "SUPPLIER" in types and row.is_supplier:
        return True
    if "CUSTOMER" in types and row.is_customer:
        return True
    return False


def list_counterparties(db: Session, *, user: User, type_: str | None) -> list[Counterparty]:
    scope = _cp_scope(user.role)
    if type_ is not None:
        if type_ not in {"SUPPLIER", "CUSTOMER"}:
            raise validation("Неизвестный тип контрагента.")
        if type_ not in scope:
            raise forbidden()
        types = {type_}
    else:
        types = scope
    rows = db.scalars(select(Counterparty).order_by(Counterparty.name)).all()
    return [r for r in rows if _cp_row_matches(r, types)]


def create_counterparty(db: Session, data, *, user: User) -> Counterparty:
    role = user.role
    is_supplier, is_customer = data.is_supplier, data.is_customer
    if role == Role.PURCHASER.value:
        is_customer = False
        if not is_supplier:
            raise forbidden()
    elif role == Role.SALES.value:
        is_supplier = False
        if not is_customer:
            raise forbidden()
    elif role != Role.ADMIN.value:
        raise forbidden()
    if not is_supplier and not is_customer:
        raise validation("Контрагент должен быть поставщиком и/или покупателем.")
    if not data.name.strip():
        raise required_field("наименование")
    cp = Counterparty(
        name=data.name.strip(),
        inn=data.inn,
        contacts=data.contacts,
        is_supplier=is_supplier,
        is_customer=is_customer,
        is_active=data.is_active,
    )
    db.add(cp)
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_CREATE", entity_type="counterparty",
        entity_id=cp.id, details={"name": cp.name},
    )
    return cp


def update_counterparty(db: Session, counterparty_id: int, data, *, user: User) -> Counterparty:
    cp = db.get(Counterparty, counterparty_id)
    if cp is None:
        raise not_found("Контрагент")
    role = user.role
    if role == Role.PURCHASER.value and not cp.is_supplier:
        raise forbidden()
    if role == Role.SALES.value and not cp.is_customer:
        raise forbidden()
    # Флаги типа меняет только администратор (решение по FR-02).
    if role != Role.ADMIN.value and (data.is_supplier is not None or data.is_customer is not None):
        if data.is_supplier is not None and data.is_supplier != cp.is_supplier:
            raise forbidden()
        if data.is_customer is not None and data.is_customer != cp.is_customer:
            raise forbidden()
    if data.name is not None:
        if not data.name.strip():
            raise required_field("наименование")
        cp.name = data.name.strip()
    if data.inn is not None:
        cp.inn = data.inn
    if data.contacts is not None:
        cp.contacts = data.contacts
    if role == Role.ADMIN.value:
        if data.is_supplier is not None:
            cp.is_supplier = data.is_supplier
        if data.is_customer is not None:
            cp.is_customer = data.is_customer
        if not cp.is_supplier and not cp.is_customer:
            raise validation("Контрагент должен быть поставщиком и/или покупателем.")
    if data.is_active is not None:
        cp.is_active = data.is_active
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="counterparty",
        entity_id=cp.id, details={"name": cp.name},
    )
    return cp


# --- Склады ------------------------------------------------------------------

def list_warehouses(db: Session) -> list[Warehouse]:
    return list(db.scalars(select(Warehouse).order_by(Warehouse.id)).all())


def create_warehouse(db: Session, data, *, user: User) -> Warehouse:
    dup = db.scalars(select(Warehouse).where(Warehouse.name == data.name)).first()
    if dup is not None:
        raise validation("Склад с таким названием уже есть.")
    wh = Warehouse(name=data.name, type=data.type, is_active=data.is_active)
    db.add(wh)
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_CREATE", entity_type="warehouse",
        entity_id=wh.id, details={"name": wh.name, "type": wh.type},
    )
    return wh


# --- Пользователи ------------------------------------------------------------

def list_users(db: Session) -> list[User]:
    return list(db.scalars(select(User).order_by(User.id)).all())


def create_user(db: Session, data, *, user: User) -> User:
    if data.role not in {r.value for r in Role}:
        raise validation("Неизвестная роль.")
    dup = db.scalars(select(User).where(User.login == data.login)).first()
    if dup is not None:
        raise validation("Логин уже используется.")
    if not data.full_name.strip():
        raise required_field("ФИО")
    created = User(login=data.login, full_name=data.full_name.strip(), role=data.role,
                   is_active=data.is_active)
    db.add(created)
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_CREATE", entity_type="user",
        entity_id=created.id, details={"login": created.login, "role": created.role},
    )
    return created


def update_user(db: Session, user_id: int, data, *, user: User) -> User:
    target = db.get(User, user_id)
    if target is None:
        raise not_found("Пользователь")
    if data.role is not None:
        if data.role not in {r.value for r in Role}:
            raise validation("Неизвестная роль.")
        target.role = data.role
    if data.full_name is not None:
        if not data.full_name.strip():
            raise required_field("ФИО")
        target.full_name = data.full_name.strip()
    if data.is_active is not None:
        if target.id == user.id and not data.is_active:
            raise validation("Нельзя блокировать свою учетную запись.")
        target.is_active = data.is_active
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="user",
        entity_id=target.id, details={"login": target.login, "role": target.role,
                                      "is_active": target.is_active},
    )
    return target


# --- Минимальные остатки (FR-06, D-08) ----------------------------------------

def list_stock_rules(db: Session) -> list[dict]:
    rows = db.execute(
        select(StockRule, Nomenclature, Warehouse)
        .join(Nomenclature, Nomenclature.id == StockRule.nomenclature_id)
        .join(Warehouse, Warehouse.id == StockRule.warehouse_id)
        .order_by(Nomenclature.name, Warehouse.name)
    ).all()
    return [
        {
            "id": rule.id,
            "nomenclature_id": rule.nomenclature_id,
            "nomenclature_name": nom.name,
            "sku": nom.sku,
            "unit": nom.unit,
            "warehouse_id": rule.warehouse_id,
            "warehouse_name": wh.name,
            "min_qty": rule.min_qty,
            "_min_qty_dec": rule.min_qty,
        }
        for rule, nom, wh in rows
    ]


def put_stock_rule(db: Session, data, *, user: User) -> StockRule:
    nom = db.get(Nomenclature, data.nomenclature_id)
    if nom is None:
        raise not_found("Номенклатура")
    wh = db.get(Warehouse, data.warehouse_id)
    if wh is None:
        raise not_found("Склад")
    min_qty = Decimal(data.min_qty)
    if min_qty < 0:
        raise validation("Минимальный остаток не может быть отрицательным.")
    rule = db.scalars(
        select(StockRule).where(
            StockRule.nomenclature_id == data.nomenclature_id,
            StockRule.warehouse_id == data.warehouse_id,
        )
    ).first()
    if rule is None:
        rule = StockRule(
            nomenclature_id=data.nomenclature_id,
            warehouse_id=data.warehouse_id,
            min_qty=min_qty,
        )
        db.add(rule)
    else:
        rule.min_qty = min_qty
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="stock_rule",
        entity_id=rule.id, details={"nomenclature": nom.name, "warehouse": wh.name,
                                    "min_qty": str(min_qty)},
    )
    return rule


# --- Настройки организации (FR-39) -------------------------------------------

def get_settings(db: Session) -> CompanySettings:
    row = db.scalars(select(CompanySettings).limit(1)).first()
    if row is None:
        raise not_found("Настройки организации")
    return row


def update_settings(db: Session, data, *, user: User) -> CompanySettings:
    row = get_settings(db)
    for field in ("name", "inn", "kpp", "address", "phone", "logo_url",
                  "director_name", "chief_accountant_name"):
        value = getattr(data, field)
        if value is not None:
            setattr(row, field, value)
    db.flush()
    log_action(
        db, user_id=user.id, action="ENTITY_UPDATE", entity_type="company_settings",
        entity_id=row.id, details=None,
    )
    return row
