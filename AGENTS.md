# AGENTS.md — «Система учета для небольшого производства» (демо)

Демо-прототип по `spec.md` (FastAPI + SQLAlchemy 2 + SQLite, серверные Jinja2-страницы,
без node.js). Точки входа: `app/main.py` (фабрика приложения), `/login` (выбор роли).

## Python on this machine (Windows) — не переустанавливать

- `python` и `python3` → Python 3.14.6 (Python Install Manager; shim
  `C:\Users\MSI\AppData\Local\Python\bin`). При ошибках вызова сначала проверь
  `python -c "import sys; print(sys.executable)"` — не предлагай переустановку Python.
- Если `python` не находится — попробуй `py` (менеджер версий). Python из
  Microsoft Store не ставить (заглушки Store удалены намеренно).
- `pip` вызывай только как `python -m pip` — голый `pip` может ссылаться на остатки
  старого Python 3.11.
- В этом проекте — виртуальное окружение: `.venv\Scripts\python.exe`
  (Windows: `Scripts\`, не `bin\`; активация в Git Bash: `source .venv/Scripts/activate`).
  Тесты: `.venv/Scripts/python.exe -m pytest tests/`
- Новые окружения — предпочтительно через uv: `uv venv`, `uv pip install -p .venv/Scripts/python.exe -r requirements.txt`.

## Архитектура и соглашения проекта

- Слои: HTTP-роутеры (`app/*/router.py`, `app/web/*_pages.py`) → сервисы (`service.py`)
  → SQLAlchemy-модели (`app/models/`). Бизнес-логика проведения — только в сервисах.
- **Decimal без float**: числа хранятся как масштабированные INTEGER (`app/types.py`,
  ScaledInt: qty ×10³, деньги ×10², средняя ×10⁴, ROUND_HALF_UP). В API — строки
  (`app/serialize.py`), в UI — фильтры Jinja (`money`, `qty`, `num`).
- SQLite: WAL + `foreign_keys=ON` + `busy_timeout=5000`; каждая транзакция —
  `BEGIN IMMEDIATE` (event `begin` в `app/db.py`). Следствия:
  - не открывай второе соединение в том же потоке, пока транзакция запроса открыта
    («database is locked»); в рендер-путях используй `request.state.db_session`;
  - транзакция открыта на любом SELECT — `commit`/`rollback` обязателен (get_db делает сам).
- Ошибки — только `app/errors.AppError` с фабриками (тексты §7.1, конверт §10.6).
  В API-роутерах не ловить: глобальный handler отдаст JSON; на страницах — flash+redirect.
- Права: capability-матрица `app/auth/permissions.py` (`ROLE_CAPS`), проверка через
  `require(...)`/`require_any(...)`; денежные поля — allow-list `can_see_field`.
  Право на чтение справочника ≠ право на редактирование.
- Аудит: `log_action` внутри транзакции операции; при ошибке —
  `log_failure_after_rollback(db, ...)` (та же сессия, не вторая!).
- Формы страниц: POST на page-роуты с `csrf_token` (проверка `csrf_check`),
  редирект 303; API `/api/v1` — JSON без CSRF (SameSite=Lax).
- Тесты: pytest, свежая БД на tmp-файл на каждый тест (`tests/conftest.py`),
  эталонные числа — контрольный пример spec.md §8.7.
- Спецификация проекта — `spec.md` (первоисточник требований), чек-лист приёмки —
  `docs/acceptance_checklist.md`.
