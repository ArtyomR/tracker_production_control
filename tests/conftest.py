"""Фикстуры тестов: свежая БД на tmp-файл, seed, TestClient (spec.md §15 «Тестируемость»)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.db as app_db
from app.main import create_app
from app.models import Base
from app.seed import seed_demo


@pytest.fixture()
def client(tmp_path):
    db_file = tmp_path / "test.db"
    url = f"sqlite:///{db_file.as_posix()}"
    app_db.init_engine(url)
    assert app_db.engine is not None and app_db.SessionLocal is not None
    Base.metadata.create_all(app_db.engine)
    with app_db.SessionLocal() as session:
        seed_demo(session)
        session.commit()
    app = create_app()
    with TestClient(app) as c:
        yield c
    app_db.engine.dispose()


@pytest.fixture()
def as_role(client):
    """Хелпер: переключить роль (демо-вход) перед запросами."""

    def _switch(role: str):
        r = client.post("/api/v1/auth/switch", json={"role": role})
        assert r.status_code == 200, r.text
        return r

    return _switch
