from hmac import compare_digest

import structlog
from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from app.services.reconciliation import reconcile_stale_awaiting_payment_orders

router = APIRouter()


@router.post("/admin/reconcile")
def reconcile(request: Request) -> JSONResponse:
    token = request.app.state.admin_token
    supplied = request.headers.getlist("x-admin-token")
    if (
        token is None
        or len(supplied) != 1
        or not compare_digest(supplied[0].encode(), token.get_secret_value().encode())
    ):
        return JSONResponse({"error": "invalid_admin_token"}, status_code=401)

    counts = reconcile_stale_awaiting_payment_orders(
        request.app.state.db_engine,
        request.app.state.reconciliation_provider,
        request_id=structlog.contextvars.get_contextvars()["request_id"],
    )
    return JSONResponse(counts)
