import asyncio
from threading import Event
from uuid import UUID, uuid4

import httpx
import pytest
from asgi_lifespan import LifespanManager
from sqlalchemy import delete, event, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.main import create_app
from app.models.payment import IdempotencyKey, Order, PaymentAttempt, StateTransition
from app.providers.razorpay import ProviderOrderRejected, ProviderOutcomeUnknown

pytestmark = pytest.mark.anyio


class FakeProvider:
    def __init__(self):
        self.calls = []
        self.on_create = self.succeed

    @staticmethod
    def succeed(receipt):
        return "order_" + receipt.removeprefix("rcpt_")

    def create_order(self, *, amount_paise, currency, receipt):
        self.calls.append((amount_paise, currency, receipt))
        return self.on_create(receipt)


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def app(provider):
    return create_app(order_provider=provider)


@pytest.fixture
async def payment(app, client):
    prefix = uuid4().hex
    body = {"amount_paise": 1299, "currency": "INR", "customer_id": prefix}
    created = await client.post(
        "/orders", headers={"Idempotency-Key": f"{prefix}-create"}, json=body
    )
    assert created.status_code == 201
    order_id = UUID(created.json()["id"])
    try:
        yield order_id, f"/orders/{order_id}/pay", {"Idempotency-Key": f"{prefix}-pay"}
    finally:
        with app.state.db_engine.begin() as db:
            ids = select(Order.id).where(Order.customer_id == prefix)
            db.execute(delete(StateTransition).where(StateTransition.order_id.in_(ids)))
            db.execute(delete(PaymentAttempt).where(PaymentAttempt.order_id.in_(ids)))
            db.execute(
                delete(IdempotencyKey).where(IdempotencyKey.key.startswith(prefix))
            )
            db.execute(delete(Order).where(Order.customer_id == prefix))


async def test_pay_reserves_before_provider_and_replays_after_restart(
    app, client, provider, payment
):
    order_id, path, headers = payment
    engine = app.state.db_engine

    def inspect_reservation(receipt):
        assert engine.pool.checkedout() == 0
        with engine.begin() as db:
            state = db.scalar(
                select(Order.status)
                .where(Order.id == order_id)
                .with_for_update(nowait=True)
            )
            assert state == "PENDING"
            [attempt] = db.execute(
                select(PaymentAttempt.id, PaymentAttempt.receipt, PaymentAttempt.status)
                .where(PaymentAttempt.order_id == order_id)
                .with_for_update(nowait=True)
            ).all()
            assert attempt == (attempt.id, f"rcpt_{attempt.id.hex}", "INITIATING")
            assert receipt == attempt.receipt
            assert db.execute(
                select(IdempotencyKey.status, IdempotencyKey.response_status)
                .where(IdempotencyKey.key == headers["Idempotency-Key"])
                .with_for_update(nowait=True)
            ).one() == ("IN_PROGRESS", None)
        return provider.succeed(receipt)

    provider.on_create = inspect_reservation
    with engine.begin() as db:
        db.execute(update(Order).where(Order.id == order_id).values(amount_paise=4599))

    first = await client.post(path, headers=headers)
    [(amount, currency, receipt)] = provider.calls
    assert (amount, currency) == (4599, "INR")
    assert first.status_code == 201
    assert first.json() == {
        "id": str(order_id),
        "status": "AWAITING_PAYMENT",
        "razorpay_order_id": provider.succeed(receipt),
    }

    async with (
        LifespanManager(create_app(order_provider=provider)) as manager,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.app), base_url="http://testserver"
        ) as fresh_client,
    ):
        replay = await fresh_client.post(
            f"/orders/{order_id.hex.upper()}/pay", headers=headers
        )
        read = await fresh_client.get(f"/orders/{order_id}")

    assert replay.status_code == 201
    assert replay.content == first.content
    assert read.json()["amount_paise"] == 4599
    assert read.json()["latest_payment_attempt"] == {
        "id": str(UUID(hex=receipt[5:])),
        "status": "LINKED",
        "razorpay_order_id": provider.succeed(receipt),
    }
    assert len(provider.calls) == 1
    with engine.connect() as db:
        assert db.execute(
            select(StateTransition.from_status, StateTransition.to_status).where(
                StateTransition.order_id == order_id
            )
        ).one() == ("PENDING", "AWAITING_PAYMENT")


async def test_definite_rejection_replays_and_allows_fresh_key(
    app, client, provider, payment
):
    order_id, path, headers = payment

    def reject(_receipt):
        raise ProviderOrderRejected("private provider detail")

    provider.on_create = reject
    result = await client.post(path, headers=headers)
    replay = await client.post(path, headers=headers)
    assert result.status_code == replay.status_code == 502
    assert result.json() == {"error": "provider_order_rejected"}
    assert result.content == replay.content
    assert (await client.get(f"/orders/{order_id}")).json()["latest_payment_attempt"][
        "status"
    ] == "FAILED"
    with app.state.db_engine.connect() as db:
        assert (
            db.scalar(
                select(IdempotencyKey.status).where(
                    IdempotencyKey.key == headers["Idempotency-Key"]
                )
            )
            == "FAILED"
        )
        assert (
            db.scalar(
                select(StateTransition.id).where(StateTransition.order_id == order_id)
            )
            is None
        )
    provider.on_create = provider.succeed
    second = await client.post(
        path, headers={"Idempotency-Key": headers["Idempotency-Key"] + "-fresh"}
    )
    assert second.status_code == 201
    assert len(provider.calls) == 2
    assert provider.calls[0][2] != provider.calls[1][2]


async def test_unknown_pay_replays_exact_cached_202_after_state_is_resolved(
    app, client, provider, payment
):
    order_id, path, headers = payment

    def timeout(_receipt):
        raise ProviderOutcomeUnknown("private provider detail")

    provider.on_create = timeout
    result = await client.post(path, headers=headers)
    read = (await client.get(f"/orders/{order_id}")).json()
    assert result.status_code == 202
    assert read["status"] == "PENDING"
    assert read["latest_payment_attempt"]["status"] == "UNKNOWN"
    assert result.json() == {
        "id": str(order_id),
        "payment_attempt_id": read["latest_payment_attempt"]["id"],
        "status": "provider_outcome_unknown",
        "status_url": f"/orders/{order_id}",
    }
    different_key = await client.post(
        path, headers={"Idempotency-Key": headers["Idempotency-Key"] + "-other"}
    )
    assert different_key.status_code == 409
    assert different_key.json() == {"error": "payment_attempt_in_flight"}
    replay = await client.post(path, headers=headers)
    assert replay.status_code == 202
    assert replay.content == result.content

    # Model the future reconciliation transaction without running a reconciler.
    receipt = provider.calls[0][2]
    provider_id = provider.succeed(receipt)
    with app.state.db_engine.begin() as db:
        assert db.execute(
            select(PaymentAttempt.status, PaymentAttempt.receipt).where(
                PaymentAttempt.order_id == order_id
            )
        ).one() == ("UNKNOWN", receipt)
        assert db.execute(
            select(
                IdempotencyKey.status,
                IdempotencyKey.response_status,
                IdempotencyKey.response_body,
            ).where(IdempotencyKey.key == headers["Idempotency-Key"])
        ).one() == ("IN_PROGRESS", 202, result.json())
        db.execute(
            update(Order)
            .where(Order.id == order_id)
            .values(
                status="AWAITING_PAYMENT",
                razorpay_order_id=provider_id,
            )
        )
        db.execute(
            update(PaymentAttempt)
            .where(PaymentAttempt.order_id == order_id)
            .values(
                status="LINKED",
                razorpay_order_id=provider_id,
            )
        )
        db.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.key == headers["Idempotency-Key"])
            .values(status="COMPLETED")
        )

    recovered = await client.post(path, headers=headers)
    assert recovered.status_code == 202
    assert recovered.content == result.content
    assert (await client.get(result.json()["status_url"])).json()[
        "latest_payment_attempt"
    ]["status"] == "LINKED"
    assert len(provider.calls) == 1


async def test_link_failure_rolls_back_and_caches_unknown(
    app, client, provider, payment
):
    order_id, path, headers = payment
    engine = app.state.db_engine

    def fail_transition(_conn, _cursor, _sql, _params, context, _executemany):
        if (
            context.isinsert
            and context.compiled.statement.table.name == "state_transitions"
        ):
            raise SQLAlchemyError("private database detail")

    event.listen(engine, "before_cursor_execute", fail_transition)
    try:
        result = await client.post(path, headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", fail_transition)

    assert result.status_code == 202
    replay = await client.post(path, headers=headers)
    assert replay.status_code == 202
    assert replay.content == result.content
    assert len(provider.calls) == 1
    with engine.connect() as db:
        assert db.execute(
            select(Order.status, Order.razorpay_order_id).where(Order.id == order_id)
        ).one() == ("PENDING", None)
        assert db.execute(
            select(
                PaymentAttempt.status,
                PaymentAttempt.last_error,
                PaymentAttempt.razorpay_order_id,
            ).where(PaymentAttempt.order_id == order_id)
        ).one() == ("UNKNOWN", "provider_link_failed", None)
        assert (
            db.scalar(
                select(StateTransition.id).where(StateTransition.order_id == order_id)
            )
            is None
        )


async def test_concurrent_same_and_different_keys_make_one_provider_call(
    app, client, provider, payment
):
    order_id, path, headers = payment
    entered, release = Event(), Event()
    alternate = {"Idempotency-Key": headers["Idempotency-Key"] + "-alternate"}

    def hold_create(receipt):
        entered.set()
        if not release.wait(10):
            raise AssertionError("concurrent requests did not finish")
        return provider.succeed(receipt)

    provider.on_create = hold_create
    first = asyncio.create_task(client.post(path, headers=headers))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        same, different = await asyncio.wait_for(
            asyncio.gather(
                client.post(path, headers=headers), client.post(path, headers=alternate)
            ),
            timeout=5,
        )
        assert same.status_code == different.status_code == 409
        assert same.json() == {"error": "idempotency_request_in_flight"}
        assert different.json() == {"error": "payment_attempt_in_flight"}
    finally:
        release.set()
        linked = await first

    assert linked.status_code == 201
    same_replay, alternate_replay = await asyncio.gather(
        client.post(path, headers=headers), client.post(path, headers=alternate)
    )
    assert same_replay.status_code == alternate_replay.status_code == 201
    assert same_replay.content == alternate_replay.content == linked.content
    assert len(provider.calls) == 1
    with app.state.db_engine.connect() as db:
        assert (
            len(
                db.scalars(
                    select(PaymentAttempt.id).where(PaymentAttempt.order_id == order_id)
                ).all()
            )
            == 1
        )


async def test_cancel_replays_and_validates_keys(client, provider, payment):
    order_id, pay_path, pay_headers = payment
    path = f"/orders/{order_id}/cancel"
    key = pay_headers["Idempotency-Key"] + "-cancel"
    headers = {"Idempotency-Key": key}
    assert (await client.post(path)).json() == {"error": "missing_idempotency_key"}
    assert (await client.post(path, headers=headers, json={})).json() == {
        "error": "validation_error"
    }
    assert (
        await client.post(f"/orders/{uuid4()}/cancel", headers=headers)
    ).status_code == 404

    first, second = await asyncio.gather(
        client.post(path, headers=headers), client.post(path, headers=headers)
    )
    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    assert first.json() == {"id": str(order_id), "status": "CANCELLED"}
    assert (await client.post(pay_path, headers=headers)).status_code == 422
    denied = await client.post(pay_path, headers=pay_headers)
    assert denied.status_code == 409
    assert denied.json() == {
        "error": "illegal_transition",
        "from": "CANCELLED",
        "to": "AWAITING_PAYMENT",
    }
    assert provider.calls == []


@pytest.mark.parametrize("unknown", [False, True])
async def test_cancel_rejects_linked_payment_attempt(
    client, provider, payment, unknown
):
    order_id, pay_path, headers = payment
    if unknown:

        def time_out(_receipt):
            raise ProviderOutcomeUnknown

        provider.on_create = time_out

    pay = await client.post(pay_path, headers=headers)
    assert pay.status_code == (202 if unknown else 201)
    rejected = await client.post(
        f"/orders/{order_id}/cancel",
        headers={"Idempotency-Key": headers["Idempotency-Key"] + "-cancel"},
    )
    assert rejected.status_code == 409
    assert rejected.json() == {"error": "payment_attempt_unresolved"}


@pytest.mark.parametrize("winner", ["pay", "cancel"])
async def test_pay_cancel_race_has_one_winner_and_no_orphan_provider_order(
    app, client, provider, payment, winner
):
    order_id, pay_path, pay_headers = payment
    cancel_path = f"/orders/{order_id}/cancel"
    cancel_headers = {"Idempotency-Key": pay_headers["Idempotency-Key"] + "-cancel"}
    engine = app.state.db_engine
    entered, release, pay_lock = Event(), Event(), Event()

    def hold_provider(receipt):
        entered.set()
        assert release.wait(10)
        return provider.succeed(receipt)

    def hold_cancel(_conn, _cursor, sql, _params, _context, _executemany):
        if sql.startswith("UPDATE orders "):
            entered.set()
            assert release.wait(10)
        if entered.is_set() and "FOR UPDATE" in sql and "FROM orders" in sql:
            pay_lock.set()

    if winner == "pay":
        provider.on_create = hold_provider
        pay_request = asyncio.create_task(client.post(pay_path, headers=pay_headers))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            cancel = await asyncio.wait_for(
                client.post(cancel_path, headers=cancel_headers), 5
            )
        finally:
            release.set()
            pay = await pay_request
        assert (pay.status_code, cancel.status_code) == (201, 409)
        assert cancel.json() == {"error": "payment_attempt_unresolved"}
    else:
        event.listen(engine, "before_cursor_execute", hold_cancel)
        cancel_request = asyncio.create_task(
            client.post(cancel_path, headers=cancel_headers)
        )
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            pay_request = asyncio.create_task(
                client.post(pay_path, headers=pay_headers)
            )
            assert await asyncio.to_thread(pay_lock.wait, 5)
            assert not pay_request.done()
        finally:
            release.set()
            cancel = await cancel_request
            event.remove(engine, "before_cursor_execute", hold_cancel)
        pay = await pay_request
        assert (pay.status_code, cancel.status_code) == (409, 200)
        assert pay.json()["error"] == "illegal_transition"

    with engine.connect() as db:
        attempt_ids = db.scalars(
            select(PaymentAttempt.razorpay_order_id).where(
                PaymentAttempt.order_id == order_id
            )
        ).all()
        transitions = db.scalars(
            select(StateTransition.to_status).where(
                StateTransition.order_id == order_id
            )
        ).all()
    if winner == "pay":
        assert len(provider.calls) == 1
        assert attempt_ids == [pay.json()["razorpay_order_id"]]
        assert transitions == ["AWAITING_PAYMENT"]
    else:
        assert provider.calls == attempt_ids == []
        assert transitions == ["CANCELLED"]


async def test_pay_input_and_global_key_validation(client, provider, payment):
    _, path, headers = payment
    create_key = headers["Idempotency-Key"].removesuffix("-pay") + "-create"
    for key in ({}, {"Idempotency-Key": " "}, {"Idempotency-Key": "x" * 1025}):
        missing_or_invalid = await client.post(path, headers=key)
        assert missing_or_invalid.status_code == 400

    injection = await client.post(path, headers=headers, json={"amount_paise": 100})
    assert injection.status_code == 422
    assert injection.json() == {"error": "validation_error"}
    reused = await client.post(path, headers={"Idempotency-Key": create_key})
    assert reused.status_code == 422
    assert reused.json() == {"error": "idempotency_key_reused_with_different_body"}
    unknown = await client.post(f"/orders/{uuid4()}/pay", headers=headers)
    malformed = await client.post("/orders/not-a-uuid/pay", headers=headers)
    assert unknown.status_code == malformed.status_code == 404
    assert provider.calls == []

    assert (await client.post(path, headers=headers)).status_code == 201
    mismatched_path = await client.post(f"/orders/{uuid4()}/pay", headers=headers)
    assert mismatched_path.status_code == 422


@pytest.mark.parametrize("state", ["CANCELLED", "PAID", "AWAITING_PAYMENT"])
async def test_pay_rejects_illegal_state(app, client, provider, payment, state):
    order_id, path, headers = payment
    with app.state.db_engine.begin() as db:
        db.execute(update(Order).where(Order.id == order_id).values(status=state))
    rejected = await client.post(path, headers=headers)
    assert rejected.status_code == 409
    assert rejected.json() == {
        "error": "illegal_transition",
        "from": state,
        "to": "AWAITING_PAYMENT",
    }
    assert provider.calls == []


async def test_pay_without_provider_leaves_key_available(
    app, client, provider, payment
):
    order_id, path, headers = payment
    app.state.order_provider = None
    unavailable = await client.post(path, headers=headers)
    assert unavailable.status_code == 503
    assert unavailable.json() == {"error": "provider_unavailable"}
    assert (
        "latest_payment_attempt" not in (await client.get(f"/orders/{order_id}")).json()
    )
    app.state.order_provider = provider
    first = await client.post(path, headers=headers)
    app.state.order_provider = None
    replay = await client.post(path, headers=headers)
    assert first.status_code == replay.status_code == 201
    assert first.content == replay.content
