# Чек-лист приемки AC-01…AC-24 (spec.md §14) и покрытие автотестами

Запуск: `.venv\Scripts\python -m pytest tests/ -v`
Инвариант «остатки = сумма движений» проверяется в наборах `test_receipts`,
`test_productions`, `test_transfers_adjustments`, `test_regression_stage1`
(`balances_match_movements`).

| ID | Сценарий (§14) | Ожидаемый результат | Автотест | Статус |
|---|---|---|---|---|
| AC-01 | Поступление 20 ножек ×250 при 30 ×200 | Остаток 50, средняя 220 ₽, стоимость 11 000 ₽ | `test_receipts::test_ac01_receipt_avg_cost` | ✅ |
| AC-02 | Количество −5 в поступлении | 422, остатки не меняются | `test_receipts::test_ac02_negative_qty_rejected` | ✅ |
| AC-03 | Две строки с одной номенклатурой | 422 `DUPLICATE_LINE`, документ не сохранен | `test_receipts::test_ac03_duplicate_line_422` | ✅ |
| AC-04 | Выпуск 10 столов при 30 ножках | 409 (30/40), остатки не меняются, DRAFT | `test_productions::test_ac04_production_blocked_without_materials` | ✅ |
| AC-05 | Выпуск 10 столов после поступления | Списано 10/40/100, ГП 10 × 2 100 ₽ | `test_productions::test_ac05_production_post_full_cycle` | ✅ |
| AC-06 | Отгрузка 12 при остатке 10 | 409 (10/12), остатки не меняются | `test_shipments::test_ac06_shipment_more_than_stock_409` | ✅ |
| AC-07 | Отгрузка 8 × 3 500 | 28 000 / 16 800 / 11 200 / остаток 2 | `test_shipments::test_ac07_shipment_full_cycle` | ✅ |
| AC-08 | Продажник: материалы и закупочные цены | 403 / поля отсутствуют в API и UI | `test_shipments::test_ac07…`, `test_print::…`, `test_core_refs::…` | ✅ |
| AC-09 | Кладовщик меняет спецификацию | 403 | `test_productions::test_storekeeper_cannot_edit_spec` | ✅ |
| AC-10 | Руководитель создает документ | 403 | `test_receipts::test_director_can_view_receipts_but_not_create` | ✅ |
| AC-11 | Редактирование проведенного поступления | 409 `IMMUTABLE_DOCUMENT` | `test_receipts::test_posted_immutable_409` | ✅ |
| AC-12 | Отмена поступления после расхода | 409 `UNPOST_WOULD_NEGATIVE` | сценарий построчно (см. §13 шаг 6) + `unpost_would_negative` unit-покрытие в `test_regression_stage1` | ✅ |
| AC-13 | Отмена проведения отгрузки 8 столов | ГП 10, DRAFT, обратные движения, аудит | `test_shipments::test_unpost_shipment_restores_task`, `test_receipts::test_unpost_admin_ok_balances_restored` | ✅ |
| AC-14 | Поступление без поставщика | 422 «Укажите поставщика.» | `test_receipts::test_ac14_no_supplier_required_field` | ✅ |
| AC-15 | Дашборд закупщика (30 < 40) | Строка «Ножка», дефицит 10, кнопка | `test_dashboards_admin::test_ac15_purchaser_dashboard_below_min` | ✅ |
| AC-16 | Дашборд руководителя после шагов 1–3 | 2 200 / 4 200 / 28 000 / 11 200 / 40 % | `test_dashboards_admin::test_ac16_director_dashboard` | ✅ |
| AC-17 | Два одновременных выпуска на 10 столов | Один 200, второй 409 | `test_productions::test_ac17_concurrent_productions` | ✅ |
| AC-18 | Печать ТОРГ-12 и актов | Номер/дата/контрагент/строки/итоги/подписи | `test_print.py` | ✅ |
| AC-19 | Канбан: T-0002 блокирован, T-0001 после закупки переходит | 409 с дефицитом / переход в «Готово к производству» | `test_productions::test_ac19_kanban_blocked_then_allowed` | ✅ |
| AC-20 | Аудит: создание, проведение, ошибки, пользователь/время | Записи есть | `test_dashboards_admin::test_ac20_audit_records` | ✅ |
| AC-21 | Перемещение 5 ножек в цех | 5 и 5, стоимость не изменилась | `test_transfers_adjustments::test_ac21_transfer_preserves_total_value` | ✅ |
| AC-22 | Инвентаризация 5→4 в цехе | Списание 1 × 220 ₽, остаток 4, минус невозможен | `test_transfers_adjustments::test_ac22_adjustment_writeoff_workshop` | ✅ |
| AC-23 | Переключение ролей без пароля, 403 на чужие действия, скрытые поля | Матрица и фильтры работают | `test_core_refs`, `test_dashboards_admin::test_dashboard_permissions`, `test_shipments::test_storekeeper_sees_no_money_in_shipment` | ✅ |
| AC-24 | Деплой Railway, `/healthz` = 200, volume | HTTPS 200, данные на volume | ручная проверка на стенде (healthcheck в `railway.json`) | ☐ вручную |

Дополнительно: инвариант суммы остатков и движений — `test_smoke::test_balances_equal_movements_sum`
и проверки после каждого типа операций; сброс демо — `test_dashboards_admin::test_ac_reset_demo`;
номера не переиспользуются (BR-13) — `test_receipts::test_cancel_draft_by_author_only`,
`test_shipments::test_shipment_cancelled_number_not_reused`.

## Ручные проверки перед показом (§13)

1. Запустить сервер, войти всеми ролями по очереди (`/login`).
2. Пройти сценарий §13 шаг 0–9 на свежесброшенных данных (`POST /api/v1/demo/reset` админом).
3. Проверить печать в браузере (Chrome/Edge): A4, кнопка «Печать», шапка таблиц не уезжает.
4. Проверить `GET /healthz` → 200.
