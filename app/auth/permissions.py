"""Матрица прав и фильтрация денежных полей (spec.md §4.2, §4.3, BR-08..BR-12).

Права проверяются на сервере на каждом запросе (capability-наборы).
Денежные поля — allow-list: поле вне списка роли не попадает в JSON/HTML
вообще (не null — отсутствие), см. BR-09/BR-11.
"""
from __future__ import annotations

from ..types import Role

# Просмотр (нет редактирования) — база для админа и руководителя.
VIEW_ONLY = {
    "dashboard.purchaser",
    "dashboard.storekeeper",
    "dashboard.production",
    "dashboard.sales",
    "dashboard.director",
    "nomenclature.view.materials",
    "nomenclature.view.products",
    "counterparties.view.suppliers",
    "counterparties.view.customers",
    "specifications.view",
    "stock.view.materials",
    "stock.view.workshop",
    "stock.view.products",
    "stock.movements.view",
    "stock.value.view",
    "receipts.view",
    "productions.view",
    "shipments.view",
    "transfers.view",
    "adjustments.view",
    "audit.view",
    "kanban.view",
    "print.receipt",
    "print.production",
    "print.shipment",
    "warehouses.view",
}

ROLE_CAPS: dict[str, set[str]] = {
    Role.ADMIN.value: VIEW_ONLY
    | {
        "nomenclature.manage.materials",
        "nomenclature.manage.products",
        "counterparties.manage.suppliers",
        "counterparties.manage.customers",
        "warehouses.manage",
        "specifications.manage",
        "specifications.availability",
        "stock_rules.manage",
        "settings.manage",
        "receipts.manage",
        "receipts.post",
        "productions.manage",
        "productions.post",
        "shipments.manage",
        "shipments.post",
        "transfers.manage",
        "transfers.post",
        "adjustments.manage",
        "adjustments.post",
        "doc.unpost",  # BR-06/FR-44: только администратор
        "audit.view.all",
        "users.manage",
        "demo.reset",
        "stock.export",
        "tasks.create",
        "task.transition.ready",
        "task.transition.in_work",
        "task.transition.release",
        "task.transition.shipped",
        "task.transition.cancel",
    },
    Role.PURCHASER.value: {
        "dashboard.purchaser",
        "nomenclature.view.materials",
        "nomenclature.manage.materials",
        "counterparties.view.suppliers",
        "counterparties.manage.suppliers",
        "stock.view.materials",
        "stock.movements.view",
        "stock_rules.manage",
        "warehouses.view",
        "receipts.view",
        "receipts.manage",
        "receipts.post",
        "print.receipt",
    },
    Role.STOREKEEPER.value: {
        "dashboard.storekeeper",
        "nomenclature.view.materials",
        "nomenclature.view.products",
        "counterparties.view.suppliers",
        "counterparties.view.customers",
        "specifications.view",  # П (BR-10: править нельзя)
        "stock.view.materials",
        "stock.view.workshop",
        "stock.view.products",
        "stock.movements.view",
        "warehouses.view",
        "receipts.view",
        "receipts.manage",
        "receipts.post",
        "print.receipt",
        "productions.view",  # П
        "print.production",
        "shipments.view",
        "shipments.manage",
        "shipments.post",
        "print.shipment",
        "transfers.view",
        "transfers.manage",
        "transfers.post",
        "adjustments.view",
        "adjustments.manage",
        "adjustments.post",
    },
    Role.PRODUCTION.value: {
        "dashboard.production",
        "nomenclature.view.materials",
        "nomenclature.view.products",
        "specifications.view",
        "specifications.manage",
        "specifications.availability",
        "stock.view.materials",
        "stock.view.workshop",
        "stock.movements.view",
        "warehouses.view",
        "productions.view",
        "productions.manage",
        "productions.post",
        "print.production",  # рендер без денежных полей (BR-11)
        "kanban.view",
        "tasks.create",
        "task.transition.ready",
        "task.transition.in_work",
        "task.transition.release",
        "task.transition.cancel",
    },
    Role.SALES.value: {
        "dashboard.sales",
        "nomenclature.view.products",
        "counterparties.view.customers",
        "counterparties.manage.customers",
        "stock.view.products",
        "stock.movements.view",
        "warehouses.view",
        "shipments.view",
        "shipments.manage",
        "shipments.post",
        "print.shipment",
        "kanban.view",
        "task.transition.shipped",
    },
    # BR-12: руководитель работает только в режиме просмотра.
    Role.DIRECTOR.value: set(VIEW_ONLY) | {"stock.export"},
}


def has_cap(role: str, cap: str) -> bool:
    return cap in ROLE_CAPS.get(role, set())


def caps_of(role: str) -> set[str]:
    return ROLE_CAPS.get(role, set())


# ---------------------------------------------------------------------------
# Фильтрация денежных полей (§4.3). Allow-list: всё вне множества — вырезается.
# ---------------------------------------------------------------------------

MONEY_ALL = "ALL"

# Какие денежные поля роль видит (базово по §4.3).
MONEY_VIEW: dict[str, object] = {
    Role.ADMIN.value: MONEY_ALL,
    Role.DIRECTOR.value: MONEY_ALL,
    Role.PURCHASER.value: {
        "purchase_price", "price", "avg_cost", "value", "unit_cost", "total_cost",
        "amount", "total_amount", "material_cost", "unit_output_cost",
        "planned_unit_cost", "cost_amount",
    },
    Role.STOREKEEPER.value: {
        "purchase_price", "price", "avg_cost", "value", "unit_cost", "total_cost",
        "amount", "total_amount", "material_cost", "unit_output_cost",
        "planned_unit_cost", "cost_amount",
    },
    Role.PRODUCTION.value: set(),  # BR-11: никаких денег
    Role.SALES.value: {"price", "amount", "total_revenue"},  # своя цена продажи и выручка
}

# Точечные исключения поверх MONEY_VIEW: (сущность, роль) → вырезаемые поля.
# Кладовщик не видит цены продажи/выручку/маржу (§4.3); производственнику
# плановая себестоимость спецификации тоже не отдаётся.
EXTRA_DENY: dict[tuple[str, str], set[str]] = {
    ("shipment", Role.STOREKEEPER.value): {"price", "amount", "total_revenue", "margin", "margin_pct"},
}


def can_see_field(role: str, entity: str, field: str) -> bool:
    allowed = MONEY_VIEW.get(role, set())
    if allowed == MONEY_ALL:
        if (entity, role) in EXTRA_DENY and field in EXTRA_DENY[(entity, role)]:
            return False
        return True
    if field not in allowed:
        return False
    deny = EXTRA_DENY.get((entity, role), set())
    return field not in deny
