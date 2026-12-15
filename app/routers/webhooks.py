import hmac
import re

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.services.webhooks import MalformedWebhook, receive_event

router = APIRouter()
MAX_BODY_BYTES = 1024 * 1024


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request) -> JSONResponse:
    signatures = request.headers.getlist("x-razorpay-signature")
    secret = request.app.state.razorpay_webhook_secret
    if (
        secret is None
        or len(signatures) != 1
        or not re.fullmatch(r"[0-9a-fA-F]{64}", signatures[0])
    ):
        return JSONResponse({"error": "invalid_signature"}, status_code=400)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            return JSONResponse({"error": "malformed_event"}, status_code=400)
        body.extend(chunk)
    raw_body = bytes(body)
    expected = hmac.digest(
        secret.get_secret_value().encode("utf-8"), raw_body, "sha256"
    )
    if not hmac.compare_digest(expected, bytes.fromhex(signatures[0])):
        return JSONResponse({"error": "invalid_signature"}, status_code=400)

    event_ids = request.headers.getlist("x-razorpay-event-id")
    if len(event_ids) != 1 or not re.fullmatch(r"[!-~]{1,255}", event_ids[0]):
        return JSONResponse({"error": "missing_event_id"}, status_code=400)

    try:
        status = await run_in_threadpool(
            receive_event, request.app.state.db_engine, event_ids[0], raw_body
        )
    except MalformedWebhook:
        return JSONResponse({"error": "malformed_event"}, status_code=400)
    return JSONResponse({"status": status})
