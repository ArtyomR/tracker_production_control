"""Движок SQLAlchemy + SQLite (spec.md §16.3).

Документированный рецепт SQLAlchemy 2 для pysqlite (serializable isolation):
isolation_level="AUTOCOMMIT" на движке отключает неявную обёртку BEGIN у драйвера,
а событие "begin" выпускает BEGIN IMMEDIATE — все транзакции сразу берут блокировку
записи, конкурентные проведения сериализуются (AC-17).
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import settings

engine: Engine | None = None
SessionLocal: sessionmaker[Session] | None = None


def init_engine(url: str | None = None) -> None:
    """Инициализация движка. В тестах вызывается с URL на tmp-файл до create_app()."""
    global engine, SessionLocal
    if engine is not None:
        # Повторная инициализация (тесты): освобождаем старые подключения.
        engine.dispose()
    url = url or settings.database_url
    if url.startswith("sqlite:///"):
        path_part = url[len("sqlite:///") :]
        if path_part and path_part != ":memory:":
            Path(path_part).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        url,
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):  # noqa: ANN001
        # Рецепт SQLAlchemy «Serializable isolation» для pysqlite: отключаем
        # неявные BEGIN/COMMIT драйвера, чтобы полностью контролировать транзакцию.
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    @event.listens_for(engine, "begin")
    def _begin_immediate(conn):  # noqa: ANN001
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)


def get_db(request: Request = None) -> Iterator[Session]:
    """Сессия на запрос. Контекст запроса уже внутри BEGIN IMMEDIATE (event "begin").

    Аннотация Request обязательна: FastAPI инжектит объект запроса только по
    типу, без аннотации параметр стал бы query-параметром и request.state
    не заполнялся бы. Сессия сохраняется в request.state.db_session:
    контекст-процессор шаблонов читает через неё же — второе соединение
    в том же потоке конфликтовало бы по блокировке BEGIN IMMEDIATE
    («database is locked»).
    """
    assert SessionLocal is not None, "init_engine() не вызван"
    db = SessionLocal()
    if request is not None:
        request.state.db_session = db
    try:
        yield db
        if db.in_transaction():
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    """create_all + регистрация всех моделей."""
    from .models import Base  # noqa: F401 — импорт регистрирует таблицы

    assert engine is not None
    Base.metadata.create_all(engine)
