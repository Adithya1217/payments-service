from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db import create_db_engine
from app.models.payment import IdempotencyKey, Order, PaymentAttempt, WebhookEvent


@pytest.fixture
def db():
    engine = create_db_engine(Settings())
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            yield connection
            transaction.rollback()
    finally:
        engine.dispose()


def test_webhook_retains_exact_bytes_and_parsed_json(db):
    events = WebhookEvent.__table__
    event_id = uuid4().hex
    body = b'{ "event" : "payment.captured", "payload": {} }\n'
    payload = {"event": "payment.captured", "payload": {}}
    db.execute(
        events.insert().values(
            razorpay_event_id=event_id,
            event_type="payment.captured",
            raw_body=body,
            payload=payload,
        )
    )

    saved = db.execute(
        select(events.c.raw_body, events.c.payload).where(
            events.c.razorpay_event_id == event_id
        )
    ).one()
    assert saved == (body, payload)


def test_only_one_active_attempt_per_order(db):
    orders = Order.__table__
    keys = IdempotencyKey.__table__
    attempts = PaymentAttempt.__table__
    order_id = uuid4()
    first_key, second_key = uuid4().hex, uuid4().hex
    db.execute(
        orders.insert().values(
            id=order_id, status="PENDING", amount_paise=100, customer_id="demo"
        )
    )
    db.execute(
        keys.insert(),
        [
            {"key": key, "request_hash": "0" * 64, "status": "IN_PROGRESS"}
            for key in (first_key, second_key)
        ],
    )
    first_id, second_id = uuid4(), uuid4()
    db.execute(
        attempts.insert().values(
            id=first_id,
            order_id=order_id,
            idempotency_key=first_key,
            receipt=f"rcpt_{first_id.hex}",
            status="UNKNOWN",
        )
    )
    second_attempt = attempts.insert().values(
        id=second_id,
        order_id=order_id,
        idempotency_key=second_key,
        receipt=f"rcpt_{second_id.hex}",
        status="LINKED",
    )

    with pytest.raises(IntegrityError) as error, db.begin_nested():
        db.execute(second_attempt)
    assert error.value.orig.diag.constraint_name == "uq_payment_attempt_active_order"

    db.execute(
        attempts.update().where(attempts.c.id == first_id).values(status="FAILED")
    )
    db.execute(second_attempt)
    statuses = db.scalars(
        select(attempts.c.status).where(attempts.c.order_id == order_id)
    )
    assert set(statuses) == {"FAILED", "LINKED"}
