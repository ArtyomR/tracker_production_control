"""Фабрика приложения (spec.md §16.2)."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import db
from .admin.router import router as admin_router
from .analytics.router import router as analytics_router
from .auth.router import router as auth_router
from .config import settings
from .core.router import router as core_router
from .errors import AppError
from .production.router import router as production_router
from .printing.router import router as printing_router
from .procurement.router import router as procurement_router
from .sales.router import router as sales_router
from .seed import auto_seed_if_empty
from .templating import STATIC_DIR
from .warehouse.router import router as warehouse_router
from .web.catalog_pages import router as catalog_pages_router
from .web.office_pages import router as office_pages_router
from .web.pages import router as pages_router
from .web.production_pages import router as production_pages_router
from .web.receipt_pages import router as receipt_pages_router
from .web.stock_pages import router as stock_pages_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if db.engine is None:
        db.init_engine()
    db.init_db()
    with db.SessionLocal() as session:
        if auto_seed_if_empty(session):
            session.commit()
    yield
    if db.engine is not None:
        db.engine.dispose()


def _is_api(request: Request) -> bool:
    # Печатные формы отвечают JSON-ошибкой (403/404), как API: это документы,
    # а не интерактивные страницы — flash-редирект там не нужен (AC-18).
    path = request.url.path
    return path.startswith("/api/") or path.startswith("/print/")


def create_app() -> FastAPI:
    app = FastAPI(
        title="Система учета для небольшого производства",
        version="1.0.0",
        description="Демонстрационный прототип (spec.md). Не промышленная система.",
        lifespan=lifespan,
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        same_site="lax",
        https_only=settings.cookie_secure,
        max_age=settings.session_max_age,
    )
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/health", include_in_schema=False)
    def health_alias() -> dict:
        """Alias /healthz для внешних супервизоров, опрашивающих /health."""
        return {"status": "ok"}

    @app.get("/v1/models", include_in_schema=False)
    def v1_models_stub() -> dict:
        """Заглушка OpenAI-образного пробы окружения: приложение — не LLM-API."""
        return {"object": "list", "data": []}

    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(core_router, prefix="/api/v1")
    app.include_router(warehouse_router, prefix="/api/v1")
    app.include_router(procurement_router, prefix="/api/v1")
    app.include_router(production_router, prefix="/api/v1")
    app.include_router(sales_router, prefix="/api/v1")
    app.include_router(admin_router, prefix="/api/v1")
    app.include_router(analytics_router, prefix="/api/v1")
    app.include_router(printing_router)
    app.include_router(pages_router)
    app.include_router(production_pages_router)
    # HTML-страницы (Этап 2: склад, закупка, справочники)
    app.include_router(stock_pages_router)
    app.include_router(receipt_pages_router)
    app.include_router(catalog_pages_router)
    # HTML-страницы (Этапы 4–5: отгрузки, перемещения, инвентаризация, админка)
    app.include_router(office_pages_router)

    @app.exception_handler(AppError)
    async def on_app_error(request: Request, exc: AppError):
        if _is_api(request):
            return JSONResponse(
                status_code=exc.http_status,
                content={
                    "error": {"code": exc.code, "message": exc.message, "details": exc.details}
                },
            )
        if exc.code == "NOT_AUTHENTICATED":
            return RedirectResponse("/login", status_code=303)
        # Страницы: flash-плашка и возврат назад (§11.1). details ограничены
        # (подписанная cookie-сессия ~4 КБ): достаточно первых позиций.
        details = exc.details
        if isinstance(details, list) and len(details) > 10:
            details = details[:10]
        request.session["flash"] = {
            "kind": "danger",
            "message": exc.message,
            "details": details,
        }
        return RedirectResponse(_safe_back(request), status_code=303)

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError):
        if _is_api(request):
            errors = exc.errors()
            message = "Некорректный запрос."
            if errors:
                first = errors[0]
                loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
                message = f"{loc}: {first.get('msg', message)}" if loc else str(first.get("msg", message))
            return JSONResponse(
                status_code=422,
                content={
                    "error": {"code": "VALIDATION_ERROR", "message": message, "details": None}
                },
            )
        request.session["flash"] = {
            "kind": "danger",
            "message": "Проверьте заполнение полей формы.",
            "details": None,
        }
        return RedirectResponse(_safe_back(request), status_code=303)

    return app


def _safe_back(request: Request) -> str:
    """Referer только относительный (без открытого редиректа), иначе «/»."""
    from urllib.parse import urlparse

    back = request.headers.get("referer") or "/"
    parsed = urlparse(back)
    if parsed.netloc or parsed.scheme not in ("", "http", "https"):
        return "/"
    return back if back.startswith("/") else "/"


app = create_app()
