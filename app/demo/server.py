from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from json import loads
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from starlette.responses import FileResponse, JSONResponse

from app.config import Settings
from app.db import create_db_engine
from app.logging import configure_logging
from app.models.payment import Order, ProviderPayment
from app.routers.health import router as health_router
from app.schemas.order import OrderCreate
from app.services import orders, payments, webhooks
from app.services.idempotency import canonical_json

ASSETS = Path(__file__).parent
ASSET_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}


class SimulatedProvider:
    order_id = "order_PortfolioDemo"

    def create_order(self, *, amount_paise: int, currency: str, receipt: str) -> str:
        self.amount_paise = amount_paise
        self.currency = currency
        return self.order_id


def run_scenario(engine: Engine) -> dict:
    fixture = OrderCreate(
        amount_paise=24900, currency="INR", customer_id="portfolio-demo"
    )
    created_status, created = orders.create_order(engine, "demo-create", fixture)
    replay_status, replay = orders.create_order(engine, "demo-create", fixture)
    created_bytes = canonical_json(created)
    replay_bytes = canonical_json(replay)
    identical = created_bytes == replay_bytes
    if (created_status, replay_status, identical) != (201, 201, True):
        raise RuntimeError("Demo create/replay failed")

    order_id = UUID(created["id"])
    provider = SimulatedProvider()
    pay_status, linked = payments.pay_order(engine, provider, order_id, "demo-pay")
    if pay_status != 201 or linked["status"] != "AWAITING_PAYMENT":
        raise RuntimeError("Demo provider link failed")

    payment_id = "pay_PortfolioDemo"
    capture = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": payment_id,
                    "order_id": provider.order_id,
                    "amount": provider.amount_paise,
                    "currency": provider.currency,
                    "status": "captured",
                    "captured": True,
                }
            }
        },
    }
    event_status = webhooks.receive_event(
        engine, "demo-capture", canonical_json(capture)
    )
    final = orders.get_order(engine, order_id)
    with engine.connect() as connection:
        order_count = connection.scalar(select(func.count()).select_from(Order))
        payment_status = connection.scalar(
            select(ProviderPayment.status).where(
                ProviderPayment.razorpay_payment_id == payment_id,
                ProviderPayment.order_id == order_id,
            )
        )
    if (
        final is None
        or final["status"] != "PAID"
        or event_status != "processed"
        or payment_status != "CAPTURED"
        or order_count != 1
    ):
        raise RuntimeError("Demo capture failed")

    return {
        "scenario": "simulated_capture",
        "create": {"status_code": created_status, "response": loads(created_bytes)},
        "replay": {
            "status_code": replay_status,
            "response": loads(replay_bytes),
            "byte_identical": identical,
            "persisted_orders": order_count,
        },
        "link": {"status_code": pay_status, "response": linked},
        "capture": {
            "event": capture["event"],
            "event_status": event_status,
            "payment_status": payment_status,
            "order_status": final["status"],
            "order_id": final["id"],
        },
    }


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    engine = create_db_engine(Settings())
    try:
        app.state.db_engine = engine
        app.state.scenario = run_scenario(engine)
        yield
    finally:
        engine.dispose()


app = FastAPI(
    title="Payments & Order Service Demo",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)
app.include_router(health_router)


@app.get("/")
def home() -> FileResponse:
    return FileResponse(ASSETS / "index.html", headers=ASSET_HEADERS)


@app.get("/demo/style.css")
def stylesheet() -> FileResponse:
    return FileResponse(
        ASSETS / "style.css", media_type="text/css", headers=ASSET_HEADERS
    )


@app.get("/demo/demo.js")
def javascript() -> FileResponse:
    return FileResponse(
        ASSETS / "demo.js", media_type="text/javascript", headers=ASSET_HEADERS
    )


@app.get("/demo/scenario")
def scenario(request: Request) -> JSONResponse:
    return JSONResponse(
        request.app.state.scenario, headers={"Cache-Control": "no-store"}
    )
