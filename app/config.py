"""Настройки приложения (spec.md §16.4)."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_URL = f"sqlite:///{(BASE_DIR / 'data' / 'tracker.db').as_posix()}"


class Settings:
    def __init__(self) -> None:
        self.secret_key = os.environ.get("SECRET_KEY", "demo-secret-key-change-me")
        self.database_url = os.environ.get("DATABASE_URL", DEFAULT_DB_URL)
        self.demo_mode = os.environ.get("DEMO_MODE", "1") not in ("0", "false", "False")
        self.session_max_age = int(os.environ.get("SESSION_MAX_AGE", str(12 * 3600)))
        # Secure-cookie включается на HTTPS-стендах (Railway). Локально выключена:
        # httpx не отправляет Secure-cookie по http, что ломало бы автотесты.
        self.cookie_secure = os.environ.get("SESSION_COOKIE_SECURE", "0") in ("1", "true", "True")


settings = Settings()
