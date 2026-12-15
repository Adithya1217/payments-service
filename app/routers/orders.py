from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response

from app.logging import set_order_id
from app.schemas.order import OrderCreate
from app.services import orders, payments
from app.services.idempotency import ResponseData, canonical_json

router = APIRouter()


def idempotency_key(request: Request) -> str | JSONResponse:
    keys = request.headers.getlist("idempotency-key")
    key = keys[0].strip(" \t") if keys else ""
    if not key:
        return JSONResponse({"error": "missing_idempotency_key"}, status_code=400)
    if len(keys) != 1 or len(key) > 1024 or not key.isprintable():
        return JSONResponse({"error": "invalid_idempotency_key"}, status_code=400)
    return key


def idempotent_response(result: ResponseData) -> Response:
    status, body = result
    # JSONB may reorder fields. Serialize fresh and cached responses the same way.
    return Response(
        canonical_json(body), status_code=status, media_type="application/json"
    )


@router.post("/orders", status_code=201)
async def create_order(request: Request) -> Response:
    key = idempotency_key(request)
    if isinstance(key, JSONResponse):
        return key

    try:
        data = OrderCreate.model_validate_json(await request.body())
    except ValidationError:
        return JSONResponse({"error": "validation_error"}, status_code=422)

    result = await run_in_threadpool(
        orders.create_order, request.app.state.db_engine, key, data
    )
    if result[0] == 201:
        set_order_id(result[1]["id"])
    return idempotent_response(result)


@router.post("/orders/{id}/pay", status_code=201)
async def pay_order(id: str, request: Request) -> Response:
    key = idempotency_key(request)
    if isinstance(key, JSONResponse):
        return key

    try:
        order_id = UUID(id)
    except ValueError:
        return JSONResponse({"error": "order_not_found"}, status_code=404)
    set_order_id(order_id)

    async for chunk in request.stream():
        if chunk:
            return JSONResponse({"error": "validation_error"}, status_code=422)

    result = await run_in_threadpool(
        payments.pay_order,
        request.app.state.db_engine,
        request.app.state.order_provider,
        order_id,
        key,
    )
    return idempotent_response(result)


@router.post("/orders/{id}/cancel")
async def cancel_order(id: str, request: Request) -> Response:
    key = idempotency_key(request)
    if isinstance(key, JSONResponse):
        return key

    try:
        order_id = UUID(id)
    except ValueError:
        return JSONResponse({"error": "order_not_found"}, status_code=404)
    set_order_id(order_id)

    async for chunk in request.stream():
        if chunk:
            return JSONResponse({"error": "validation_error"}, status_code=422)

    result = await run_in_threadpool(
        orders.cancel_order, request.app.state.db_engine, order_id, key
    )
    return idempotent_response(result)


@router.get("/orders/{id}")
def get_order(id: str, request: Request) -> JSONResponse:
    try:
        order_id = UUID(id)
    except ValueError:
        return JSONResponse({"error": "order_not_found"}, status_code=404)
    set_order_id(order_id)

    body = orders.get_order(request.app.state.db_engine, order_id)
    if body is None:
        return JSONResponse({"error": "order_not_found"}, status_code=404)
    return JSONResponse(body)
