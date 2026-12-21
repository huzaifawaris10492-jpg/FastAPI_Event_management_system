"""Application factory."""

from pathlib import Path
from fastapi.staticfiles import StaticFiles
import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.exceptions import AppError, register_exception_handlers
from app.core.logging import configure_logging
from app.database.session import get_engine, init_engine
from app.tasks import notifications as notification_tasks
from app.tasks.expiry import run_sweeper

logger = logging.getLogger(__name__)

DESCRIPTION = """
Multi-role backend for publishing events, booking seats, capacity control, waitlists,
simulated payments, coupons, notifications, reviews and reporting.

**Authentication:** register, log in, then use the *Authorize* button with your token.
Payments are **simulated** (test tokens only); e-mail is **mocked**.
Money values are decimal strings with two decimals; all timestamps are UTC.
"""


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    init_engine()
    sweeper: asyncio.Task[None] | None = None
    if settings.expiry_sweeper_enabled:
        sweeper = asyncio.create_task(run_sweeper())
    try:
        yield
    finally:
        if sweeper is not None:
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeper
        await notification_tasks.drain_pending()
        await get_engine().dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description=DESCRIPTION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
    register_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")
    frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
    if frontend_dir.is_dir():
        app.mount("/console", StaticFiles(directory=frontend_dir, html=True), name="console")

    @app.get("/health", tags=["Health"])
    async def health() -> dict[str, str]:
        """Liveness plus a database round trip."""
        try:
            async with get_engine().connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception as exc:
            logger.exception("Health check failed")
            raise AppError("Database unavailable.", code="database_unavailable") from exc
        return {"status": "ok"}

    return app


app = create_app()
