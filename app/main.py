from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from re import fullmatch
from time import perf_counter
from uuid import uuid4

import structlog
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from app.config import Settings
from app.db import create_db_engine
from app.logging import configure_logging, log_context, log_failure
from app.providers.razorpay import (
    OrderProvider,
    RazorpayOrderProvider,
    ReconciliationProvider,
)
from app.routers.admin import router as admin_router
from app.routers.health import router as health_router
from app.routers.orders import router as orders_router
from app.routers.webhooks import router as webhooks_router
from app.services.reconciliation import run_scheduled_reconciliation

logger = structlog.get_logger()


def create_app(
    settings: Settings | None = None, *, order_provider: OrderProvider | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        config = settings if settings is not None else Settings()
        app.state.razorpay_webhook_secret = config.razorpay_webhook_secret
        app.state.order_provider = order_provider
        if order_provider is None and config.razorpay_key_id is not None:
            app.state.order_provider = RazorpayOrderProvider(config)
        engine = create_db_engine(config)
        app.state.db_engine = engine
        app.state.admin_token = config.admin_token
        provider = app.state.order_provider
        app.state.reconciliation_provider = (
            provider if isinstance(provider, ReconciliationProvider) else None
        )
        scheduler = None
        app.state.reconciliation_scheduler = None
        try:
            if config.reconciliation_enabled:
                scheduler = BackgroundScheduler(timezone="UTC")
                scheduler.add_job(
                    run_scheduled_reconciliation,
                    trigger="interval",
                    minutes=5,
                    args=(engine, app.state.reconciliation_provider),
                    coalesce=True,
                    max_instances=1,
                )
                scheduler.start()
                app.state.reconciliation_scheduler = scheduler
            yield
        finally:
            if scheduler is not None and scheduler.running:
                scheduler.shutdown()
            engine.dispose()

    app = FastAPI(
        title="Payments & Order Service",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def log_request(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        supplied = request.headers.getlist("x-request-id")
        request_id = (
            supplied[0]
            if len(supplied) == 1
            and fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", supplied[0])
            else str(uuid4())
        )
        with log_context(request_id):
            started_at = perf_counter()
            try:
                response = await call_next(request)
            except Exception as exc:  # noqa: BLE001 - API error boundary
                # Handle the exception here so the original never reaches
                # Starlette's outer error middleware or the ASGI server.
                log_failure("http_request_failed", exc)
                response = JSONResponse(
                    {"error": "internal_error", "request_id": request_id},
                    status_code=500,
                )
            response.headers["X-Request-ID"] = request_id
            route = request.scope.get("route")
            logger.info(
                "http_request",
                method=request.method,
                route=route.path if route else None,
                status_code=response.status_code,
                duration_ms=round((perf_counter() - started_at) * 1000, 2),
            )
            return response

    app.include_router(admin_router)
    app.include_router(health_router)
    app.include_router(orders_router)
    app.include_router(webhooks_router)
    return app


app = create_app()
