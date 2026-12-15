import asyncio
import hmac
import json
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select
from sqlalchemy.exc import SQLAlchemyError

from app.main import create_app
from app.models.payment import (
    IdempotencyKey,
    Order,
    PaymentAttempt,
    ProviderPayment,
    StateTransition,
    WebhookEvent,
)
from app.providers.razorpay import OrderProvider
from app.services import webhooks

pytestmark = pytest.mark.anyio
PATH = "/webhooks/razorpay"
SIGNING_FIXTURE = "fake-webhook-signing-secret"
AMOUNT = 1299


@pytest.fixture
def provider():
    return Mock(spec=OrderProvider)


@pytest.fixture
def app(monkeypatch, provider):
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", SIGNING_FIXTURE)
    return create_app(order_provider=provider)


@pytest.fixture
def order(app):
    prefix = uuid4().hex
    order_id = uuid4()
    provider_id = "order_" + prefix
    engine = app.state.db_engine
    with engine.begin() as db:
        db.execute(
            Order.__table__.insert().values(
                id=order_id,
                status="AWAITING_PAYMENT",
                amount_paise=AMOUNT,
                currency="INR",
                customer_id=prefix,
                razorpay_order_id=provider_id,
            )
        )
    try:
        yield order_id, provider_id, prefix
    finally:
        with engine.begin() as db:
            ids = select(Order.id).where(Order.customer_id == prefix)
            db.execute(delete(StateTransition).where(StateTransition.order_id.in_(ids)))
            db.execute(delete(ProviderPayment).where(ProviderPayment.order_id.in_(ids)))
            db.execute(delete(PaymentAttempt).where(PaymentAttempt.order_id.in_(ids)))
            db.execute(
                delete(IdempotencyKey).where(IdempotencyKey.key.startswith(prefix))
            )
            db.execute(
                delete(WebhookEvent).where(
                    WebhookEvent.razorpay_event_id.startswith(prefix)
                )
            )
            db.execute(delete(Order).where(Order.customer_id == prefix))


def payment_body(provider_id, payment_id, status="captured", **fields):
    return (
        json.dumps(
            {
                "event": f"payment.{status}",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": payment_id,
                            "order_id": provider_id,
                            "status": status,
                            "amount": AMOUNT,
                            "currency": "INR",
                            **fields,
                        }
                    }
                },
            },
            indent=2,
        ).encode()
        + b"\n"
    )


def signed_headers(event_id, raw):
    return {
        "X-Razorpay-Event-Id": event_id,
        "X-Razorpay-Signature": hmac.digest(
            SIGNING_FIXTURE.encode(), raw, "sha256"
        ).hex(),
    }


async def deliver(client, event_id, raw):
    return await client.post(PATH, content=raw, headers=signed_headers(event_id, raw))


def order_state(app, order_id):
    with app.state.db_engine.connect() as db:
        return db.execute(
            select(Order.status, Order.razorpay_payment_id).where(Order.id == order_id)
        ).one()


def payment_states(app, order_id):
    with app.state.db_engine.connect() as db:
        return dict(
            db.execute(
                select(
                    ProviderPayment.razorpay_payment_id, ProviderPayment.status
                ).where(ProviderPayment.order_id == order_id)
            ).all()
        )


def inbox_entry(app, event_id):
    with app.state.db_engine.connect() as db:
        return db.execute(
            select(
                WebhookEvent.raw_body, WebhookEvent.payload, WebhookEvent.processed_at
            ).where(WebhookEvent.razorpay_event_id == event_id)
        ).one_or_none()


async def test_webhook_authenticates_exact_bytes_and_deduplicates_concurrently(
    app, client, order
):
    order_id, provider_id, prefix = order
    raw = payment_body(provider_id, f"pay_{prefix}")
    event_id = prefix + "-capture"
    tampered = await client.post(
        PATH, content=b"{", headers=signed_headers(event_id, raw)
    )
    assert tampered.status_code == 400
    assert tampered.json() == {"error": "invalid_signature"}
    assert inbox_entry(app, event_id) is None

    replies = await asyncio.gather(*(deliver(client, event_id, raw) for _ in range(20)))
    assert all(reply.status_code == 200 for reply in replies)
    assert sorted(reply.json()["status"] for reply in replies) == ["duplicate"] * 19 + [
        "processed"
    ]
    saved = inbox_entry(app, event_id)
    assert saved.raw_body == raw
    assert saved.payload == json.loads(raw)
    assert saved.processed_at is not None
    assert order_state(app, order_id) == ("PAID", f"pay_{prefix}")
    read = await client.get(f"/orders/{order_id}")
    assert read.json()["status"] == "PAID"
    with app.state.db_engine.connect() as db:
        assert db.execute(
            select(StateTransition.from_status, StateTransition.to_status).where(
                StateTransition.order_id == order_id
            )
        ).one() == ("AWAITING_PAYMENT", "PAID")


async def test_payment_failed_webhook_keeps_order_awaiting_payment(app, client, order):
    order_id, provider_id, prefix = order
    payment_id = f"pay_{prefix}"
    failed = await deliver(
        client, prefix + "-failed", payment_body(provider_id, payment_id, "failed")
    )
    assert failed.json() == {"status": "processed"}
    assert payment_states(app, order_id) == {payment_id: "FAILED"}
    assert order_state(app, order_id) == ("AWAITING_PAYMENT", None)


async def test_failed_then_captured_same_payment_marks_order_paid(app, client, order):
    order_id, provider_id, prefix = order
    payment_id = f"pay_{prefix}"
    for status in ("authorized", "failed", "captured"):
        result = await deliver(
            client, f"{prefix}-{status}", payment_body(provider_id, payment_id, status)
        )
        assert result.json() == {"status": "processed"}
    assert payment_states(app, order_id) == {payment_id: "CAPTURED"}
    assert order_state(app, order_id) == ("PAID", payment_id)


@pytest.mark.parametrize("status", ["failed", "authorized"])
async def test_delayed_failed_event_does_not_downgrade_captured_payment(
    app, client, order, status
):
    order_id, provider_id, prefix = order
    payment_id = f"pay_{prefix}"
    await deliver(client, prefix + "-capture", payment_body(provider_id, payment_id))
    delayed = await deliver(
        client, f"{prefix}-{status}", payment_body(provider_id, payment_id, status)
    )
    assert delayed.json() == {"status": "ignored"}
    assert payment_states(app, order_id) == {payment_id: "CAPTURED"}
    assert order_state(app, order_id) == ("PAID", payment_id)


async def test_second_capture_keeps_first_payment_and_logs_manual_review(
    app, client, order, capsys
):
    order_id, provider_id, prefix = order
    first, second = f"pay_{prefix}first", f"pay_{prefix}second"
    for payment_id in (first, second):
        result = await deliver(
            client, prefix + payment_id, payment_body(provider_id, payment_id)
        )
        assert result.json() == {"status": "processed"}
    assert payment_states(app, order_id) == {first: "CAPTURED", second: "CAPTURED"}
    assert order_state(app, order_id) == ("PAID", first)
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    reviews = [
        message
        for message in messages
        if message["event"] == "additional_capture_manual_review"
    ]
    assert [review["order_id"] for review in reviews] == [str(order_id)]


async def test_signed_webhook_failure_redacts_input_and_rolls_back(
    app, client, order, monkeypatch, capsys
):
    order_id, provider_id, prefix = order
    event_id = prefix + "-failed-write"
    raw = payment_body(provider_id, f"pay_{prefix}", notes="private-signed-body")
    headers = signed_headers(event_id, raw)
    apply = webhooks.apply_payment

    def apply_then_fail(*args):
        apply(*args)
        raise SQLAlchemyError("private-sql-parameter")

    monkeypatch.setattr(webhooks, "apply_payment", apply_then_fail)
    response = await client.post(PATH, content=raw, headers=headers)

    assert response.status_code == 500
    request_id = response.headers["X-Request-ID"]
    assert response.json() == {"error": "internal_error", "request_id": request_id}
    logs = capsys.readouterr().out
    for value in (
        SIGNING_FIXTURE,
        headers["X-Razorpay-Signature"],
        "private-signed-body",
        "private-sql-parameter",
    ):
        assert value not in logs + response.text
    for entry in map(json.loads, logs.splitlines()):
        assert entry["request_id"] == request_id
        assert entry["order_id"] == str(order_id)
    assert order_state(app, order_id) == ("AWAITING_PAYMENT", None)
    assert payment_states(app, order_id) == {}
    assert inbox_entry(app, event_id) is None
    with app.state.db_engine.connect() as db:
        assert (
            db.scalar(
                select(StateTransition.id).where(StateTransition.order_id == order_id)
            )
            is None
        )


@pytest.mark.parametrize(
    "fields", [{"amount": AMOUNT + 1}, {"currency": "USD"}, {"order_id": None}]
)
async def test_signed_events_without_matching_payment_data_leave_order_unchanged(
    app, client, order, fields
):
    order_id, provider_id, prefix = order
    raw = payment_body(provider_id, f"pay_{prefix}", **fields)
    result = await deliver(client, prefix + "-mismatch", raw)
    assert result.json() == {"status": "ignored"}
    assert order_state(app, order_id) == ("AWAITING_PAYMENT", None)
    assert payment_states(app, order_id) == {}


async def test_payment_id_cannot_be_moved_to_another_order(app, client, order):
    order_id, provider_id, prefix = order
    second_id = uuid4()
    second_provider_id = provider_id + "second"
    with app.state.db_engine.begin() as db:
        db.execute(
            Order.__table__.insert().values(
                id=second_id,
                status="AWAITING_PAYMENT",
                amount_paise=AMOUNT,
                currency="INR",
                customer_id=prefix,
                razorpay_order_id=second_provider_id,
            )
        )
    payment_id = f"pay_{prefix}"
    failed = await deliver(
        client, prefix + "-failed", payment_body(provider_id, payment_id, "failed")
    )
    capture = await deliver(
        client, prefix + "-capture", payment_body(second_provider_id, payment_id)
    )
    assert failed.json() == {"status": "processed"}
    assert capture.json() == {"status": "ignored"}
    assert order_state(app, second_id) == ("AWAITING_PAYMENT", None)
    assert payment_states(app, order_id) == {payment_id: "FAILED"}


async def test_early_event_stays_durable_and_pending_for_m4(
    app, client, order, provider
):
    _, _, prefix = order
    provider_id = f"order_{prefix}unlinked"
    raw = payment_body(provider_id, f"pay_{prefix}")
    event_id = prefix + "-early"
    entered, release = Event(), Event()

    def hold_provider(**_kwargs):
        entered.set()
        assert release.wait(10)
        return provider_id

    provider.create_order.side_effect = hold_provider
    created = await client.post(
        "/orders",
        headers={"Idempotency-Key": prefix + "-create"},
        json={"amount_paise": AMOUNT, "currency": "INR", "customer_id": prefix},
    )
    assert created.status_code == 201
    order_id = created.json()["id"]
    pay = asyncio.create_task(
        client.post(
            f"/orders/{order_id}/pay", headers={"Idempotency-Key": prefix + "-pay"}
        )
    )
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        result = await asyncio.wait_for(deliver(client, event_id, raw), 5)
        assert result.json() == {"status": "pending_link"}
        assert (await client.get(f"/orders/{order_id}")).json()["status"] == "PENDING"
    finally:
        release.set()
        linked = await pay
    assert linked.status_code == 201
    assert linked.json()["razorpay_order_id"] == provider_id
    assert (await deliver(client, event_id, raw)).json() == {"status": "duplicate"}
    saved = inbox_entry(app, event_id)
    assert saved.raw_body == raw
    assert saved.processed_at is None
    assert (await client.get(f"/orders/{order_id}")).json()[
        "status"
    ] == "AWAITING_PAYMENT"


@pytest.mark.parametrize(
    "raw",
    [
        b"{",
        b"[]",
        b'{"event":"payment.captured","payload":{}}',
        b'{"event":"example","bad":NaN}',
        b'{"event":"example","bad":"\\u0000"}',
    ],
)
async def test_signed_malformed_events_are_not_saved(app, client, order, raw):
    event_id = order[2] + "-malformed"
    result = await deliver(client, event_id, raw)
    assert result.status_code == 400
    assert result.json() == {"error": "malformed_event"}
    assert inbox_entry(app, event_id) is None


async def test_webhook_requires_event_id_and_stores_unsupported_event(
    app, client, order
):
    event_id = order[2] + "-unsupported"
    raw = b'{"event":"refund.processed","payload":{}}'
    headers = signed_headers(event_id, raw)
    del headers["X-Razorpay-Event-Id"]
    rejected = await client.post(PATH, content=raw, headers=headers)
    assert rejected.status_code == 400
    assert rejected.json() == {"error": "missing_event_id"}
    result = await deliver(client, event_id, raw)
    assert result.json() == {"status": "ignored"}
    assert inbox_entry(app, event_id).processed_at is not None


async def test_webhook_is_disabled_when_signing_secret_is_blank(app, client, order):
    app.state.razorpay_webhook_secret = None
    event_id = order[2] + "-disabled"
    result = await deliver(client, event_id, b'{"event":"refund.processed"}')
    assert result.status_code == 400
    assert result.json() == {"error": "invalid_signature"}
    assert inbox_entry(app, event_id) is None


async def test_webhook_processing_rolls_back_entire_transaction_on_error(
    app, client, order
):
    order_id, provider_id, prefix = order
    raw = payment_body(provider_id, f"pay_{prefix}")
    event_id = prefix + "-retry"
    engine = app.state.db_engine

    def fail_transition(_conn, _cursor, _sql, _params, context, _executemany):
        if (
            context.isinsert
            and context.compiled.statement.table.name == "state_transitions"
        ):
            raise SQLAlchemyError("fixture transition failure")

    event.listen(engine, "before_cursor_execute", fail_transition)
    try:
        result = await deliver(client, event_id, raw)
    finally:
        event.remove(engine, "before_cursor_execute", fail_transition)

    assert result.status_code == 500
    assert result.json()["error"] == "internal_error"
    assert inbox_entry(app, event_id) is None
    assert payment_states(app, order_id) == {}
    assert order_state(app, order_id) == ("AWAITING_PAYMENT", None)
    retry = await deliver(client, event_id, raw)
    assert retry.json() == {"status": "processed"}
    assert order_state(app, order_id) == ("PAID", f"pay_{prefix}")
