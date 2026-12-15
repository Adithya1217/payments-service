import asyncio
import hmac
import json
from datetime import UTC, datetime, timedelta
from math import ceil, floor
from threading import Event
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from apscheduler.events import EVENT_JOB_EXECUTED
from asgi_lifespan import LifespanManager
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.main import create_app
from app.models.payment import (
    IdempotencyKey,
    Order,
    PaymentAttempt,
    ProviderPayment,
    StateTransition,
    WebhookEvent,
)
from app.providers.razorpay import (
    ProviderOrderRejected,
    ProviderOutcomeUnknown,
    ReconciliationProvider,
)
from app.services.reconciliation import run_scheduled_reconciliation

pytestmark = pytest.mark.anyio
ADMIN = {"X-Admin-Token": "fixture-admin-token"}
WEBHOOK_SECRET = b"fixture-webhook-secret"
AMOUNT = 1299


@pytest.fixture
def provider():
    fake = Mock(spec=ReconciliationProvider)
    fake.create_order.return_value = "order_" + uuid4().hex
    fake.list_orders.return_value = []
    fake.list_payments.return_value = []
    fake.fetch_order.side_effect = lambda order_id: provider_order(order_id, None)
    return fake


@pytest.fixture
def app(monkeypatch, provider):
    monkeypatch.setenv("ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", WEBHOOK_SECRET.decode())
    return create_app(order_provider=provider)


@pytest.fixture
async def order(app, client):
    prefix = uuid4().hex
    response = await client.post(
        "/orders",
        headers={"Idempotency-Key": prefix + "-create"},
        json={"customer_id": prefix, "amount_paise": AMOUNT, "currency": "INR"},
    )
    assert response.status_code == 201
    order_id = UUID(response.json()["id"])
    try:
        yield order_id, prefix
    finally:
        with app.state.db_engine.begin() as db:
            for model in (StateTransition, ProviderPayment, PaymentAttempt):
                db.execute(delete(model).where(model.order_id == order_id))
            db.execute(
                delete(WebhookEvent).where(
                    WebhookEvent.razorpay_event_id.startswith(prefix)
                )
            )
            db.execute(
                delete(IdempotencyKey).where(IdempotencyKey.key.startswith(prefix))
            )
            db.execute(delete(Order).where(Order.id == order_id))


async def pay(client, order):
    order_id, prefix = order
    return await client.post(
        f"/orders/{order_id}/pay", headers={"Idempotency-Key": prefix + "-pay"}
    )


async def sweep(client):
    response = await client.post("/admin/reconcile", headers=ADMIN)
    assert response.status_code == 200
    return response.json(), response.headers["X-Request-ID"]


def age(app, order, *, attempt=False, **values):
    model = PaymentAttempt if attempt else Order
    key = PaymentAttempt.order_id if attempt else Order.id
    with app.state.db_engine.begin() as db:
        db.execute(
            update(model)
            .where(key == order[0])
            .values(updated_at=datetime.now(UTC) - timedelta(minutes=12), **values)
        )


def provider_order(order_id, receipt, **fields):
    return {
        "id": order_id,
        "entity": "order",
        "amount": AMOUNT,
        "currency": "INR",
        "receipt": receipt,
        "status": "created",
        **fields,
    }


def provider_payment(provider_id, status, **fields):
    return {
        "id": "pay_" + uuid4().hex,
        "entity": "payment",
        "order_id": provider_id,
        "amount": AMOUNT,
        "currency": "INR",
        "captured": status == "captured",
        "status": status,
        **fields,
    }


async def webhook(client, order, payment):
    event_id = order[1] + "-" + uuid4().hex
    raw = json.dumps(
        {
            "event": "payment." + payment["status"],
            "payload": {"payment": {"entity": payment}},
        },
        indent=2,
    ).encode()
    response = await client.post(
        "/webhooks/razorpay",
        content=raw,
        headers={
            "X-Razorpay-Event-Id": event_id,
            "X-Razorpay-Signature": hmac.digest(WEBHOOK_SECRET, raw, "sha256").hex(),
        },
    )
    assert response.status_code == 200
    return response.json()["status"], event_id


def state(app, order):
    with Session(app.state.db_engine) as session:
        local = session.get_one(Order, order[0])
        attempt = session.scalars(
            select(PaymentAttempt).where(PaymentAttempt.order_id == order[0])
        ).one()
        record = session.get_one(IdempotencyKey, order[1] + "-pay")
        return local, attempt, record


def counts(*, repaired=0, skipped=0, unresolved=0):
    return {
        "scanned": repaired + skipped + unresolved,
        "repaired": repaired,
        "skipped": skipped,
        "unresolved": unresolved,
    }


async def unknown(client, provider, app, order):
    provider.create_order.side_effect = ProviderOutcomeUnknown
    response = await pay(client, order)
    assert response.status_code == 202
    age(app, order, attempt=True)
    return response


async def test_unknown_pay_replays_exact_cached_202_after_reconciliation(
    app, client, provider, order, capsys
):
    original = await unknown(client, provider, app, order)
    provider.list_orders.return_value = [
        provider_order(provider.create_order.return_value, state(app, order)[1].receipt)
    ]
    result, request_id = await sweep(client)
    assert result == counts(repaired=1)
    replay = await pay(client, order)
    assert replay.status_code == original.status_code
    assert replay.content == original.content
    local, attempt, record = state(app, order)
    assert (local.status, attempt.status, record.status) == (
        "AWAITING_PAYMENT",
        "LINKED",
        "COMPLETED",
    )
    assert local.razorpay_order_id == attempt.razorpay_order_id
    assert provider.create_order.call_count == 1
    repairs = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if '"reconciliation_repair"' in line
    ]
    assert len(repairs) == 1
    assert {
        key: repairs[0][key]
        for key in (
            "event",
            "level",
            "request_id",
            "order_id",
            "from",
            "to",
            "provider_status",
        )
    } == {
        "event": "reconciliation_repair",
        "level": "info",
        "request_id": request_id,
        "order_id": str(order[0]),
        "from": "PENDING",
        "to": "AWAITING_PAYMENT",
        "provider_status": "created",
    }


async def test_late_pay_rejection_does_not_discard_successful_recovery(
    app, client, provider, order
):
    original_started, release_original = Event(), Event()
    retry_started, release_retry = Event(), Event()
    provider_id = provider.create_order.return_value

    def original_create(**kwargs):
        original_started.set()
        assert release_original.wait(5)
        raise ProviderOrderRejected

    def recovery_create(**kwargs):
        retry_started.set()
        assert release_retry.wait(5)
        return provider_id

    def create(**kwargs):
        return next(creates)(**kwargs)

    creates = iter((original_create, recovery_create))
    provider.create_order.side_effect = create
    original = asyncio.create_task(pay(client, order))
    recovery = None
    try:
        assert await asyncio.to_thread(original_started.wait, 5)
        age(app, order, attempt=True)
        recovery = asyncio.create_task(sweep(client))
        assert await asyncio.to_thread(retry_started.wait, 5)
        release_original.set()
        first = await original
        assert first.status_code == 202
        order_id, prefix = order
        another = await client.post(
            f"/orders/{order_id}/pay", headers={"Idempotency-Key": prefix + "-another"}
        )
        assert another.status_code == 409
        assert another.json() == {"error": "payment_attempt_in_flight"}
        cancel = await client.post(
            f"/orders/{order_id}/cancel",
            headers={"Idempotency-Key": prefix + "-cancel"},
        )
        assert cancel.status_code == 409
        assert cancel.json() == {"error": "payment_attempt_unresolved"}
    finally:
        release_original.set()
        release_retry.set()
        await original
        if recovery is not None:
            result, _ = await recovery

    assert result == counts(repaired=1)
    local, attempt, record = state(app, order)
    assert (local.status, attempt.status, record.status) == (
        "AWAITING_PAYMENT",
        "LINKED",
        "COMPLETED",
    )
    assert local.razorpay_order_id == attempt.razorpay_order_id == provider_id
    assert provider.create_order.call_count == 2
    assert (
        provider.create_order.call_args_list[0]
        == provider.create_order.call_args_list[1]
    )
    replay = await pay(client, order)
    assert replay.status_code == 202
    assert replay.content == first.content


async def test_recovery_rejection_does_not_discard_outstanding_pay_success(
    app, client, provider, order
):
    original_started, release_original = Event(), Event()
    provider_id = provider.create_order.return_value

    def create(**kwargs):
        if original_started.is_set():
            raise ProviderOrderRejected
        original_started.set()
        assert release_original.wait(5)
        return provider_id

    provider.create_order.side_effect = create
    original = asyncio.create_task(pay(client, order))
    try:
        assert await asyncio.to_thread(original_started.wait, 5)
        age(app, order, attempt=True)
        assert (await sweep(client))[0] == counts(unresolved=1)
        local, attempt, record = state(app, order)
        assert (local.status, attempt.status, record.status) == (
            "PENDING",
            "UNKNOWN",
            "IN_PROGRESS",
        )
        assert record.response_status is None
    finally:
        release_original.set()
        response = await original

    assert response.status_code == 201
    local, attempt, record = state(app, order)
    assert (local.status, attempt.status, record.status) == (
        "AWAITING_PAYMENT",
        "LINKED",
        "COMPLETED",
    )
    assert local.razorpay_order_id == attempt.razorpay_order_id == provider_id
    assert provider.create_order.call_count == 2
    assert (
        provider.create_order.call_args_list[0]
        == provider.create_order.call_args_list[1]
    )


async def test_receipt_search_paginates_and_incomplete_coverage_stays_unknown(
    app, client, provider, order
):
    original = await unknown(client, provider, app, order)
    attempt = state(app, order)[1]
    first = [provider_order("order_" + str(i), None) for i in range(99)]
    first.append(provider_order(provider.create_order.return_value, attempt.receipt))
    provider.list_orders.side_effect = [first, ProviderOutcomeUnknown]
    before = datetime.now(UTC).timestamp()
    result, _ = await sweep(client)
    after = datetime.now(UTC).timestamp()
    assert result == counts(unresolved=1)
    first_call, second_call = [
        call.kwargs for call in provider.list_orders.call_args_list
    ]
    assert first_call == {
        "receipt": attempt.receipt,
        "start": floor(attempt.created_at.timestamp() - 300),
        "end": first_call["end"],
        "count": 100,
        "skip": 0,
    }
    assert ceil(before + 300) <= first_call["end"] <= ceil(after + 300)
    assert second_call == {**first_call, "skip": 100}
    assert state(app, order)[1].status == "UNKNOWN"
    assert state(app, order)[2].status == "IN_PROGRESS"
    assert (await pay(client, order)).content == original.content
    assert provider.create_order.call_count == 1

    age(app, order, attempt=True)
    provider.list_orders.side_effect = [
        first[:-1] + [provider_order("order_Other", None)],
        [first[-1]],
    ]
    assert (await sweep(client))[0] == counts(repaired=1)
    assert state(app, order)[0].razorpay_order_id == first[-1]["id"]


@pytest.mark.parametrize(
    "problem", ["bad_amount", "ambiguous", "malformed", "limit", "repeating"]
)
async def test_unsafe_receipt_coverage_never_recreates(
    app, client, provider, order, problem, monkeypatch
):
    await unknown(client, provider, app, order)
    receipt = state(app, order)[1].receipt
    pages = {
        "bad_amount": [provider_order("order_Bad", receipt, amount=1)],
        "ambiguous": [provider_order(f"order_{i}", receipt) for i in range(2)],
        "malformed": [{"id": "order_Bad"}],
        "limit": [provider_order(f"order_{i}", None) for i in range(100)],
        "repeating": [provider_order(f"order_{i}", None) for i in range(100)],
    }
    if problem == "limit":
        monkeypatch.setattr("app.services.reconciliation.MAX_PAGES", 1)
    provider.list_orders.return_value = pages[problem]
    assert (await sweep(client))[0] == counts(unresolved=1)
    assert state(app, order)[1].status == "UNKNOWN"
    assert provider.create_order.call_count == 1


async def test_empty_receipt_scan_retries_same_receipt_and_backs_off_on_duplicate(
    app, client, provider, order
):
    await unknown(client, provider, app, order)
    receipt = state(app, order)[1].receipt
    assert (await sweep(client))[0] == counts(unresolved=1)
    assert provider.create_order.call_count == 2
    first, retry = provider.create_order.call_args_list
    assert retry == first
    assert retry.kwargs == {
        "amount_paise": AMOUNT,
        "currency": "INR",
        "receipt": receipt,
    }
    assert (await sweep(client))[0] == counts()
    age(app, order, attempt=True)
    provider.list_orders.return_value = [
        provider_order(provider.create_order.return_value, receipt)
    ]
    assert (await sweep(client))[0] == counts(repaired=1)
    assert provider.create_order.call_count == 2


@pytest.mark.parametrize("rejected_retry", [False, True])
async def test_crash_before_first_response_caches_only_resolved_outcome(
    app, client, provider, order, rejected_retry
):
    await unknown(client, provider, app, order)
    age(app, order, attempt=True, status="INITIATING")
    with app.state.db_engine.begin() as db:
        db.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.key == order[1] + "-pay")
            .values(response_status=None, response_body=None)
        )
    assert (await pay(client, order)).status_code == 409
    provider.create_order.side_effect = (
        ProviderOrderRejected if rejected_retry else None
    )
    if rejected_retry:
        assert (await sweep(client))[0] == counts(unresolved=1)
        local, attempt, record = state(app, order)
        assert (local.status, attempt.status, record.status) == (
            "PENDING",
            "UNKNOWN",
            "IN_PROGRESS",
        )
        assert record.response_status is None
        assert (await pay(client, order)).status_code == 409
        age(app, order, attempt=True)
        provider.list_orders.return_value = [
            provider_order(provider.create_order.return_value, attempt.receipt)
        ]

    assert (await sweep(client))[0] == counts(repaired=1)
    response = await pay(client, order)
    local, attempt, record = state(app, order)
    assert (response.status_code, local.status, attempt.status, record.status) == (
        201,
        "AWAITING_PAYMENT",
        "LINKED",
        "COMPLETED",
    )
    assert provider.create_order.call_count == 2


async def test_replays_verified_pending_webhook_once_after_linkage(
    app, client, provider, order
):
    original = await unknown(client, provider, app, order)
    provider_id = provider.create_order.return_value
    payment = provider_payment(provider_id, "captured")
    status, event_id = await webhook(client, order, payment)
    assert status == "pending_link"
    assert state(app, order)[0].status == "PENDING"
    provider.list_orders.return_value = [
        provider_order(provider_id, state(app, order)[1].receipt)
    ]
    assert (await sweep(client))[0] == counts(repaired=2)
    assert (await sweep(client))[0] == counts()
    local, _, record = state(app, order)
    assert (local.status, local.razorpay_payment_id) == ("PAID", payment["id"])
    assert record.status == "COMPLETED"
    assert (await pay(client, order)).content == original.content
    with Session(app.state.db_engine) as session:
        assert session.get_one(WebhookEvent, event_id).processed_at is not None
        transitions = session.scalars(
            select(StateTransition.to_status)
            .where(StateTransition.order_id == order[0])
            .order_by(StateTransition.id)
        ).all()
        assert transitions == ["AWAITING_PAYMENT", "PAID"]


async def test_large_payment_collection_repairs_missing_capture_and_preserves_capture_wins(
    app, client, provider, order
):
    response = await pay(client, order)
    provider_id = response.json()["razorpay_order_id"]
    capture = provider_payment(provider_id, "captured")
    failed = provider_payment(provider_id, "failed", id=capture["id"])
    assert (await webhook(client, order, failed))[0] == "processed"
    age(app, order)
    failures = [provider_payment(provider_id, "failed") for _ in range(100)]
    provider.list_payments.return_value = [*failures, capture]
    assert (await sweep(client))[0] == counts(repaired=1)
    provider.list_payments.assert_called_once_with(provider_id)
    assert (await webhook(client, order, failed))[0] == "ignored"
    assert state(app, order)[0].razorpay_payment_id == capture["id"]
    assert (await pay(client, order)).content == response.content
    with Session(app.state.db_engine) as session:
        assert session.get_one(ProviderPayment, capture["id"]).status == "CAPTURED"
        assert session.get_one(ProviderPayment, failures[0]["id"]).status == "FAILED"


async def test_failed_attempt_updates_payment_only_and_missing_capture_stays_awaiting(
    app, client, provider, order
):
    provider_id = (await pay(client, order)).json()["razorpay_order_id"]
    age(app, order)
    failed = provider_payment(provider_id, "failed")
    provider.list_payments.return_value = [failed]
    assert (await sweep(client))[0] == counts(repaired=1)
    assert (await sweep(client))[0] == counts(unresolved=1)
    assert state(app, order)[0].status == "AWAITING_PAYMENT"
    with Session(app.state.db_engine) as session:
        assert session.get_one(ProviderPayment, failed["id"]).status == "FAILED"


@pytest.mark.parametrize(
    "field", ["order_id", "amount", "currency", "captured", "provider_id"]
)
async def test_disagreed_payment_data_leaves_state_unchanged(
    app, client, provider, order, field
):
    provider_id = (await pay(client, order)).json()["razorpay_order_id"]
    age(app, order)
    payment = provider_payment(provider_id, "captured")
    if field == "provider_id":
        provider.fetch_order.side_effect = None
        provider.fetch_order.return_value = provider_order("order_Other", None)
    else:
        payment[field] = {
            "order_id": "order_Other",
            "amount": 999,
            "currency": "USD",
            "captured": False,
        }[field]
    provider.list_payments.return_value = [payment]
    assert (await sweep(client))[0] == counts(unresolved=1)
    local, _, _ = state(app, order)
    assert local.status == "AWAITING_PAYMENT"
    assert local.reconciliation_lease_owner is None
    with Session(app.state.db_engine) as session:
        assert session.get(ProviderPayment, payment["id"]) is None


async def test_concurrent_reconciliation_leases_without_holding_database_lock(
    app, client, provider, order
):
    provider_id = (await pay(client, order)).json()["razorpay_order_id"]
    age(app, order)
    started, finish = Event(), Event()

    def fetch(order_id):
        assert app.state.db_engine.pool.checkedout() == 0
        with Session(app.state.db_engine) as session:
            current = session.get_one(Order, order[0], with_for_update={"nowait": True})
            assert current.reconciliation_lease_owner is not None
        started.set()
        assert finish.wait(5)
        return provider_order(order_id, None)

    provider.fetch_order.side_effect = fetch
    provider.list_payments.return_value = [provider_payment(provider_id, "captured")]
    task = asyncio.create_task(sweep(client))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert (await sweep(client))[0] == counts(skipped=1)
    finally:
        finish.set()
        result, _ = await task
    assert result == counts(repaired=1)
    assert provider.fetch_order.call_count == 1
    assert state(app, order)[0].reconciliation_lease_until is None


async def test_fresh_orders_and_current_leases_are_skipped(
    app, client, provider, order
):
    await pay(client, order)
    assert (await sweep(client))[0] == counts()
    age(
        app,
        order,
        reconciliation_lease_owner="another-worker",
        reconciliation_lease_until=datetime.now(UTC) + timedelta(minutes=1),
    )
    assert (await sweep(client))[0] == counts(skipped=1)
    provider.fetch_order.assert_not_called()
    age(app, order, reconciliation_lease_until=datetime.now(UTC) - timedelta(minutes=1))
    assert (await sweep(client))[0] == counts(unresolved=1)
    assert state(app, order)[0].reconciliation_lease_until is None


@pytest.mark.parametrize(
    "header", [[], [("X-Admin-Token", "wrong")], list(ADMIN.items()) * 2]
)
async def test_admin_rejects_missing_wrong_or_duplicate_token(client, provider, header):
    response = await client.post("/admin/reconcile", headers=header)
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_admin_token"}
    provider.list_orders.assert_not_called()


async def test_scheduler_is_off_by_default_and_blank_token_disables_admin(
    monkeypatch, app, client
):
    assert app.state.reconciliation_scheduler is None
    monkeypatch.setenv("ADMIN_TOKEN", "")
    other_app = create_app()
    async with (
        LifespanManager(other_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=other_app), base_url="http://testserver"
        ) as other_client,
    ):
        assert (
            await other_client.post("/admin/reconcile", headers=ADMIN)
        ).status_code == 401


async def test_scheduler_runs_shared_job_at_five_minute_intervals(
    monkeypatch, provider
):
    monkeypatch.setenv("RECONCILIATION_ENABLED", "true")
    app = create_app(order_provider=provider)
    async with LifespanManager(app):
        scheduler = app.state.reconciliation_scheduler
        assert scheduler.running
        [job] = scheduler.get_jobs()
        assert job.trigger.interval == timedelta(minutes=5)
        assert job.max_instances == 1
        assert job.func.__name__ == "run_scheduled_reconciliation"
        done = Event()
        scheduler.add_listener(lambda event: done.set(), EVENT_JOB_EXECUTED)
        job.modify(next_run_time=datetime.now(UTC))
        assert await asyncio.to_thread(done.wait, 5)
    assert not scheduler.running


async def test_scheduled_failure_logs_job_and_order_without_provider_detail(
    app, client, provider, order, capsys
):
    assert (await pay(client, order)).status_code == 201
    age(app, order)
    provider.fetch_order.side_effect = RuntimeError("private-scheduler-provider-detail")
    capsys.readouterr()

    with pytest.raises(
        RuntimeError, match="^Scheduled reconciliation failed$"
    ) as error:
        await asyncio.to_thread(
            run_scheduled_reconciliation, app.state.db_engine, provider
        )
    assert error.value.__context__ is None
    logs = capsys.readouterr().out
    assert "private-scheduler-provider-detail" not in logs
    entry = json.loads(logs)
    assert entry["event"] == "reconciliation_job_failed"
    assert entry["level"] == "error"
    assert str(UUID(entry["request_id"])) == entry["request_id"]
    assert entry["order_id"] == str(order[0])
    assert state(app, order)[0].status == "AWAITING_PAYMENT"


async def test_invalid_payment_collection_applies_no_partial_updates(
    app, client, provider, order
):
    provider_id = (await pay(client, order)).json()["razorpay_order_id"]
    age(app, order)
    capture = provider_payment(provider_id, "captured")
    provider.list_payments.return_value = [capture, capture]
    assert (await sweep(client))[0] == counts(unresolved=1)
    local, _, _ = state(app, order)
    assert local.status == "AWAITING_PAYMENT"
    assert local.reconciliation_lease_owner is None
    with Session(app.state.db_engine) as session:
        assert session.get(ProviderPayment, capture["id"]) is None


async def test_webhook_capture_wins_while_reconciliation_is_fetching(
    app, client, provider, order
):
    provider_id = (await pay(client, order)).json()["razorpay_order_id"]
    age(app, order)
    capture = provider_payment(provider_id, "captured")
    late_failure = provider_payment(provider_id, "failed", id=capture["id"])
    started, finish = Event(), Event()

    def fetch(*args, **kwargs):
        started.set()
        assert finish.wait(5)
        return [late_failure]

    provider.list_payments.side_effect = fetch
    task = asyncio.create_task(sweep(client))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert (await webhook(client, order, capture))[0] == "processed"
    finally:
        finish.set()
        result, _ = await task
    assert result == counts(skipped=1)
    local, _, _ = state(app, order)
    assert local.status == "PAID"
    assert local.razorpay_payment_id == capture["id"]
    assert local.reconciliation_lease_owner is None
    with Session(app.state.db_engine) as session:
        assert session.get_one(ProviderPayment, capture["id"]).status == "CAPTURED"


async def test_expired_worker_cannot_apply_a_late_capture_after_lease_changes(
    app, client, provider, order
):
    provider_id = (await pay(client, order)).json()["razorpay_order_id"]
    age(app, order)
    capture = provider_payment(provider_id, "captured")
    started, finish = Event(), Event()

    def fetch(*args, **kwargs):
        started.set()
        assert finish.wait(5)
        return [capture]

    provider.list_payments.side_effect = fetch
    task = asyncio.create_task(sweep(client))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        age(
            app,
            order,
            reconciliation_lease_owner="replacement",
            reconciliation_lease_until=datetime.now(UTC) + timedelta(minutes=1),
        )
    finally:
        finish.set()
        result, _ = await task
    assert result == counts(skipped=1)
    local, _, _ = state(app, order)
    assert local.status == "AWAITING_PAYMENT"
    assert local.reconciliation_lease_owner == "replacement"
    with Session(app.state.db_engine) as session:
        assert session.get(ProviderPayment, capture["id"]) is None


async def test_rejected_recovery_keeps_receipt_reserved_and_replays_cached_202(
    app, client, provider, order
):
    original = await unknown(client, provider, app, order)
    provider.create_order.side_effect = ProviderOrderRejected
    assert (await sweep(client))[0] == counts(unresolved=1)
    local, attempt, record = state(app, order)
    assert (local.status, attempt.status, record.status) == (
        "PENDING",
        "UNKNOWN",
        "IN_PROGRESS",
    )
    replay = await pay(client, order)
    assert replay.status_code == 202
    assert replay.content == original.content


async def test_recovery_rejection_after_lease_takeover_keeps_receipt_reserved(
    app, client, provider, order
):
    original = await unknown(client, provider, app, order)
    receipt = state(app, order)[1].receipt
    provider_id = provider.create_order.return_value
    started, finish = Event(), Event()

    def delayed_create(**kwargs):
        assert kwargs == {"amount_paise": AMOUNT, "currency": "INR", "receipt": receipt}
        started.set()
        assert finish.wait(5)
        return provider_id

    provider.create_order.side_effect = delayed_create
    expired_worker = asyncio.create_task(sweep(client))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        age(
            app,
            order,
            reconciliation_lease_until=datetime.now(UTC) - timedelta(seconds=1),
        )
        provider.create_order.side_effect = ProviderOrderRejected
        assert (await sweep(client))[0] == counts(unresolved=1)

        local, attempt, record = state(app, order)
        assert (local.status, attempt.status, record.status) == (
            "PENDING",
            "UNKNOWN",
            "IN_PROGRESS",
        )
        assert attempt.receipt == receipt
        cancelled = await client.post(
            f"/orders/{order[0]}/cancel",
            headers={"Idempotency-Key": order[1] + "-cancel"},
        )
        assert cancelled.status_code == 409
        assert cancelled.json()["error"] == "payment_attempt_unresolved"
        second_pay = await client.post(
            f"/orders/{order[0]}/pay",
            headers={"Idempotency-Key": order[1] + "-second-pay"},
        )
        assert second_pay.status_code == 409
        assert second_pay.json()["error"] == "payment_attempt_in_flight"
        assert provider.create_order.call_count == 3
        assert {
            call.kwargs["receipt"] for call in provider.create_order.call_args_list
        } == {receipt}
    finally:
        finish.set()
        expired_result, _ = await expired_worker

    assert expired_result == counts(skipped=1)
    age(app, order, attempt=True)
    provider.list_orders.return_value = [provider_order(provider_id, receipt)]
    assert (await sweep(client))[0] == counts(repaired=1)
    local, attempt, record = state(app, order)
    assert (local.status, attempt.status, record.status) == (
        "AWAITING_PAYMENT",
        "LINKED",
        "COMPLETED",
    )
    assert local.razorpay_order_id == provider_id
    replay = await pay(client, order)
    assert replay.status_code == original.status_code
    assert replay.content == original.content
