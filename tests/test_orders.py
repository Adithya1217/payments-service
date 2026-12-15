import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from asgi_lifespan import LifespanManager
from sqlalchemy import delete, event, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.main import create_app
from app.models.payment import IdempotencyKey, Order, PaymentAttempt, StateTransition

pytestmark = pytest.mark.anyio


@pytest.fixture
def order_request(app, client):
    key = uuid4().hex
    body = {"amount_paise": 100, "currency": "INR", "customer_id": f"test-é-{key}"}
    yield body, {"Idempotency-Key": key}
    with app.state.db_engine.begin() as db:
        db.execute(delete(PaymentAttempt).where(PaymentAttempt.idempotency_key == key))
        db.execute(delete(IdempotencyKey).where(IdempotencyKey.key == key))
        db.execute(delete(Order).where(Order.customer_id == body["customer_id"]))


async def test_create_get_and_replay_after_order_changes(app, client, order_request):
    body, headers = order_request
    created = await client.post("/orders", headers=headers, json=body)
    assert created.status_code == 201
    saved = created.json()
    order_id = UUID(saved["id"])
    created_at = datetime.fromisoformat(saved["created_at"])
    assert created_at.utcoffset() == timedelta(0)
    assert saved == {
        **body,
        "id": str(order_id),
        "created_at": saved["created_at"],
        "status": "PENDING",
    }

    read = await client.get(f"/orders/{order_id}")
    assert read.status_code == 200
    assert read.json() == {**saved, "updated_at": saved["created_at"]}
    with app.state.db_engine.begin() as db:
        assert (
            db.scalar(
                select(StateTransition.id).where(StateTransition.order_id == order_id)
            )
            is None
        )
        db.execute(
            update(Order).where(Order.id == order_id).values(status="AWAITING_PAYMENT")
        )

    different_encoding = json.dumps(dict(reversed(list(body.items()))), indent=2)
    async with (
        LifespanManager(create_app()) as manager,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.app),
            base_url="http://testserver",
        ) as fresh_client,
    ):
        replay = await fresh_client.post(
            "/orders",
            headers={**headers, "Content-Type": "application/json"},
            content=different_encoding,
        )
        current = await fresh_client.get(f"/orders/{order_id}")
    assert replay.status_code == 201
    assert replay.content == created.content
    assert current.json()["status"] == "AWAITING_PAYMENT"


async def test_order_includes_only_latest_attempt_public_fields(
    app, client, order_request
):
    body, headers = order_request
    created = await client.post("/orders", headers=headers, json=body)
    order_id = UUID(created.json()["id"])
    key = headers["Idempotency-Key"]
    oldest, latest = uuid4(), uuid4()
    now = datetime.now(UTC)
    with app.state.db_engine.begin() as db:
        db.execute(
            PaymentAttempt.__table__.insert(),
            [
                {
                    "id": attempt_id,
                    "order_id": order_id,
                    "idempotency_key": key,
                    "receipt": f"rcpt_{attempt_id.hex}",
                    "status": status,
                    "razorpay_order_id": provider_id,
                    "last_error": "private provider detail",
                    "created_at": created_at,
                }
                for attempt_id, status, provider_id, created_at in (
                    (oldest, "FAILED", None, now - timedelta(seconds=1)),
                    (latest, "LINKED", "order_test", now),
                )
            ],
        )
    response = await client.get(f"/orders/{order_id}")
    assert response.status_code == 200
    assert response.json()["latest_payment_attempt"] == {
        "id": str(latest),
        "status": "LINKED",
        "razorpay_order_id": "order_test",
    }
    assert "private provider detail" not in response.text


async def test_same_key_different_body(client, order_request):
    body, headers = order_request
    first = await client.post("/orders", headers=headers, json=body)
    mismatch = await client.post(
        "/orders", headers=headers, json={**body, "amount_paise": 101}
    )
    replay = await client.post("/orders", headers=headers, json=body)
    assert first.status_code == replay.status_code == 201
    assert replay.content == first.content
    assert mismatch.status_code == 422
    assert mismatch.json() == {"error": "idempotency_key_reused_with_different_body"}


@pytest.mark.parametrize("key", [None, " \t"])
async def test_missing_or_blank_key(client, order_request, key):
    body, _ = order_request
    headers = {} if key is None else {"Idempotency-Key": key}
    response = await client.post("/orders", headers=headers, json=body)
    assert response.status_code == 400
    assert response.json() == {"error": "missing_idempotency_key"}


@pytest.mark.parametrize(
    "overrides",
    [{"amount_paise": amount} for amount in (-1, 0, 99, 100.0, "100", True, 2**63)]
    + [
        {"currency": "USD"},
        {"customer_id": " \t\n"},
        {"customer_id": "private\x00text"},
        {"customer_id": 123},
        {"extra": "private text"},
    ],
)
async def test_invalid_body_does_not_consume_key(client, order_request, overrides):
    body, headers = order_request
    invalid = await client.post("/orders", headers=headers, json={**body, **overrides})
    assert invalid.status_code == 422
    assert invalid.json() == {"error": "validation_error"}
    valid = await client.post("/orders", headers=headers, json=body)
    assert valid.status_code == 201


async def test_malformed_json(client, order_request):
    _, headers = order_request
    response = await client.post(
        "/orders",
        headers={**headers, "Content-Type": "application/json"},
        content=b'{"customer_id":"\xff"}',
    )
    assert response.status_code == 422
    assert response.json() == {"error": "validation_error"}


async def test_missing_order(client):
    for order_id in (str(uuid4()), "not-a-uuid"):
        response = await client.get(f"/orders/{order_id}")
        assert response.status_code == 404
        assert response.json() == {"error": "order_not_found"}


async def test_in_progress_key_without_cached_response(app, client, order_request):
    body, headers = order_request
    request_hash = hashlib.sha256(
        b"POST/orders"
        + json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    with app.state.db_engine.begin() as db:
        db.execute(
            IdempotencyKey.__table__.insert().values(
                key=headers["Idempotency-Key"],
                request_hash=request_hash,
                status="IN_PROGRESS",
            )
        )
    response = await client.post("/orders", headers=headers, json=body)
    assert response.status_code == 409
    assert response.json() == {"error": "idempotency_request_in_flight"}


async def test_failed_cache_write_rolls_back_order_and_key(app, client, order_request):
    body, headers = order_request
    engine = app.state.db_engine

    def fail_cache_write(_conn, _cursor, _sql, _params, context, _executemany):
        if (
            context.isupdate
            and context.compiled.statement.table.name == "idempotency_keys"
        ):
            raise SQLAlchemyError("private database detail")

    event.listen(engine, "before_cursor_execute", fail_cache_write)
    try:
        failed = await client.post("/orders", headers=headers, json=body)
    finally:
        event.remove(engine, "before_cursor_execute", fail_cache_write)
    assert failed.status_code == 500
    assert failed.json() == {
        "error": "internal_error",
        "request_id": failed.headers["X-Request-ID"],
    }
    with engine.connect() as db:
        assert (
            db.scalar(select(Order.id).where(Order.customer_id == body["customer_id"]))
            is None
        )
        assert (
            db.scalar(
                select(IdempotencyKey.key).where(
                    IdempotencyKey.key == headers["Idempotency-Key"]
                )
            )
            is None
        )
    retry = await client.post("/orders", headers=headers, json=body)
    assert retry.status_code == 201


async def test_100_concurrent_requests_create_one_order(app, client, order_request):
    body, headers = order_request
    responses = await asyncio.gather(
        *(client.post("/orders", headers=headers, json=body) for _ in range(100))
    )

    assert {response.status_code for response in responses} == {201}
    assert len({response.content for response in responses}) == 1
    order_id = UUID(responses[0].json()["id"])
    with app.state.db_engine.connect() as db:
        assert db.scalars(
            select(Order.id).where(Order.customer_id == body["customer_id"])
        ).all() == [order_id]
        [record] = db.execute(
            select(
                IdempotencyKey.status,
                IdempotencyKey.response_status,
                IdempotencyKey.response_body,
            ).where(IdempotencyKey.key == headers["Idempotency-Key"])
        ).all()
    assert record == ("COMPLETED", 201, responses[0].json())
