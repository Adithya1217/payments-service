from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil, floor
from typing import Literal
from uuid import UUID, uuid4

import structlog
from sqlalchemy import and_, func, or_, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.logging import log_context, log_failure, set_order_id
from app.models.payment import IdempotencyKey, Order, PaymentAttempt, WebhookEvent
from app.providers.razorpay import (
    ProviderOrderRejected,
    ProviderOutcomeUnknown,
    ReconciliationProvider,
    valid_order_id,
)
from app.services.payments import find_active_attempt, link_provider_order
from app.services.webhooks import (
    PAYMENT_STATUS_RANK,
    MalformedWebhook,
    PaymentEvent,
    apply_payment,
    log_additional_capture,
    parse_payment,
    parse_payment_entity,
)

logger = structlog.get_logger()
STALE_AFTER = timedelta(minutes=10)
LEASE_DURATION = timedelta(minutes=2)
PAGE_SIZE = 100
MAX_PAGES = 20
Outcome = Literal["repaired", "skipped", "unresolved"]


@dataclass(frozen=True)
class Recovery:
    attempt_id: UUID
    created_at: datetime
    receipt: str


@dataclass(frozen=True)
class Claim:
    order_id: UUID
    owner: str
    amount_paise: int
    currency: str
    provider_id: str | None
    recovery: Recovery | None


@dataclass(frozen=True)
class Repair:
    order_id: UUID
    before: str
    after: str
    provider_status: str

    def log(self) -> None:
        logger.info(
            "reconciliation_repair",
            order_id=str(self.order_id),
            to=self.after,
            provider_status=self.provider_status,
            **{"from": self.before},
        )


def _eligible_orders(cutoff: datetime):
    return (
        select(Order, PaymentAttempt)
        .outerjoin(
            PaymentAttempt,
            and_(
                PaymentAttempt.order_id == Order.id,
                PaymentAttempt.status.in_(("INITIATING", "UNKNOWN")),
            ),
        )
        .where(
            or_(
                and_(
                    Order.status == "PENDING",
                    Order.razorpay_order_id.is_(None),
                    PaymentAttempt.updated_at < cutoff,
                ),
                and_(
                    Order.status == "AWAITING_PAYMENT",
                    Order.razorpay_order_id.is_not(None),
                    Order.updated_at < cutoff,
                ),
            )
        )
    )


def _claim(engine: Engine, order_id: UUID, cutoff: datetime) -> Claim | None:
    with Session(engine) as session, session.begin():
        row = session.execute(
            _eligible_orders(cutoff)
            .where(
                Order.id == order_id,
                or_(
                    Order.reconciliation_lease_until.is_(None),
                    Order.reconciliation_lease_until < func.now(),
                ),
            )
            .with_for_update(of=Order, skip_locked=True)
        ).one_or_none()
        if row is None:
            return None
        order, attempt = row
        recovery = None
        if attempt is not None and order.status == "PENDING":
            # Read the attempt again under the order lock. The join may have seen
            # its old status while the original request was committing a result.
            session.refresh(attempt, with_for_update=True)
            if (
                attempt.status not in ("INITIATING", "UNKNOWN")
                or attempt.updated_at >= cutoff
            ):
                return None
            recovery = Recovery(attempt.id, attempt.created_at, attempt.receipt)
            # Keep this marker even if the lease expires before a result arrives.
            attempt.status = "UNKNOWN"
        owner = str(uuid4())
        order.reconciliation_lease_owner = owner
        order.reconciliation_lease_until = (
            session.scalar(select(func.now())) + LEASE_DURATION
        )
        return Claim(
            order.id,
            owner,
            order.amount_paise,
            order.currency,
            order.razorpay_order_id,
            recovery,
        )


@contextmanager
def _leased_order(engine: Engine, claim: Claim):
    with Session(engine) as session, session.begin():
        order = session.get_one(Order, claim.order_id, with_for_update=True)
        if order.reconciliation_lease_owner != claim.owner:
            yield session, None
            return
        if order.reconciliation_lease_until <= session.scalar(
            select(func.clock_timestamp())
        ):
            yield session, None
        else:
            yield session, order
        order.reconciliation_lease_owner = None
        order.reconciliation_lease_until = None


def _pages(fetch: Callable[[int], list[dict]]) -> Iterator[dict]:
    skip = 0
    seen = set()
    for _ in range(MAX_PAGES):
        page = fetch(skip)
        if not isinstance(page, list) or len(page) > PAGE_SIZE:
            raise ProviderOutcomeUnknown
        for item in page:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise ProviderOutcomeUnknown
            if item["id"] in seen:
                raise ProviderOutcomeUnknown
            seen.add(item["id"])
            yield item
        if len(page) < PAGE_SIZE:
            return
        skip += len(page)
    raise ProviderOutcomeUnknown


def _valid_order(entity: dict) -> bool:
    return (
        isinstance(entity, dict)
        and entity.get("entity") == "order"
        and valid_order_id(entity.get("id"))
        and type(entity.get("amount")) is int
        and 0 < entity["amount"] < 2**63
        and isinstance(entity.get("currency"), str)
        and len(entity["currency"]) == 3
        and entity.get("status") in ("created", "attempted", "paid")
    )


def _amount_matches(entity: dict, claim: Claim) -> bool:
    return (
        entity["amount"] == claim.amount_paise and entity["currency"] == claim.currency
    )


def _find_provider_order(
    provider: ReconciliationProvider, claim: Claim, recovery: Recovery
) -> dict | None:
    scan_started_at = datetime.now(UTC)
    start = floor(recovery.created_at.timestamp() - 300)
    end = ceil(scan_started_at.timestamp() + 300)
    match = None
    for entity in _pages(
        lambda skip: provider.list_orders(
            receipt=recovery.receipt, start=start, end=end, count=PAGE_SIZE, skip=skip
        )
    ):
        if (
            not _valid_order(entity)
            or "receipt" not in entity
            or not (entity["receipt"] is None or isinstance(entity["receipt"], str))
        ):
            raise ProviderOutcomeUnknown
        if entity["receipt"] == recovery.receipt:
            if match is not None or not _amount_matches(entity, claim):
                raise ProviderOutcomeUnknown
            match = entity
    return match


def _finish_recovery(
    engine: Engine,
    claim: Claim,
    recovery: Recovery,
    provider_id: str | None,
    provider_status: str,
) -> Outcome:
    with _leased_order(engine, claim) as (session, order):
        if (
            order is None
            or order.status != "PENDING"
            or order.razorpay_order_id is not None
        ):
            return "skipped"
        attempt = session.get_one(
            PaymentAttempt, recovery.attempt_id, with_for_update=True
        )
        if attempt.status not in ("INITIATING", "UNKNOWN"):
            return "skipped"
        if provider_id is None:
            attempt.status = "UNKNOWN"
            attempt.updated_at = datetime.now(UTC)
            attempt.last_error = "provider_outcome_unknown"
            return "unresolved"
        record = session.get_one(
            IdempotencyKey, attempt.idempotency_key, with_for_update=True
        )
        link_provider_order(session, order, attempt, record, provider_id)
        repair = Repair(order.id, "PENDING", order.status, provider_status)
    repair.log()
    return "repaired"


def _recover(
    engine: Engine, provider: ReconciliationProvider, claim: Claim, recovery: Recovery
) -> Outcome:
    provider_id = None
    status = "unknown"
    try:
        match = _find_provider_order(provider, claim, recovery)
        if match is None:
            # Recheck the lease after pagination and before issuing a write.
            with Session(engine) as session:
                owns_lease = session.scalar(
                    select(Order.id).where(
                        Order.id == claim.order_id,
                        Order.reconciliation_lease_owner == claim.owner,
                        Order.reconciliation_lease_until > func.clock_timestamp(),
                    )
                )
            if owns_lease is None:
                return "skipped"
            provider_id = provider.create_order(
                amount_paise=claim.amount_paise,
                currency=claim.currency,
                receipt=recovery.receipt,
            )
            if not valid_order_id(provider_id):
                raise ProviderOutcomeUnknown
            status = "created"
        else:
            provider_id, status = match["id"], match["status"]
    except (ProviderOrderRejected, ProviderOutcomeUnknown):
        # A rejection only settles this call. An older create, including one
        # issued under an expired lease, may still succeed with the same receipt.
        provider_id = None

    try:
        return _finish_recovery(engine, claim, recovery, provider_id, status)
    except IntegrityError:
        # A provider ID already owned by another row cannot be linked.
        return _finish_recovery(engine, claim, recovery, None, "unknown")


def _fetch_payments(
    provider: ReconciliationProvider, claim: Claim
) -> tuple[str, list[PaymentEvent]]:
    provider_id = claim.provider_id
    assert provider_id is not None
    order = provider.fetch_order(provider_id)
    if (
        not _valid_order(order)
        or order["id"] != provider_id
        or not _amount_matches(order, claim)
    ):
        raise ProviderOutcomeUnknown

    collection = provider.list_payments(provider_id)
    if not isinstance(collection, list):
        raise ProviderOutcomeUnknown
    payments = []
    seen_ids = set()
    for entity in collection:
        if not isinstance(entity, dict):
            raise ProviderOutcomeUnknown
        status = entity.get("status")
        if (
            entity.get("entity") != "payment"
            or not isinstance(status, str)
            or status.upper() not in PAYMENT_STATUS_RANK
            or (status.upper() == "CAPTURED" and entity.get("captured") is not True)
        ):
            raise ProviderOutcomeUnknown
        payment = parse_payment_entity(entity, status.upper())
        if (
            payment.payment_id in seen_ids
            or payment.provider_order_id != provider_id
            or not _amount_matches(entity, claim)
        ):
            raise ProviderOutcomeUnknown
        seen_ids.add(payment.payment_id)
        payments.append(payment)
    return order["status"], payments


def _reconcile_payments(
    engine: Engine, provider: ReconciliationProvider, claim: Claim
) -> Outcome:
    try:
        provider_status, payments = _fetch_payments(provider, claim)
    except (ProviderOutcomeUnknown, MalformedWebhook):
        with _leased_order(engine, claim) as (_, order):
            return (
                "unresolved"
                if order is not None and order.status == "AWAITING_PAYMENT"
                else "skipped"
            )

    reviews = []
    with _leased_order(engine, claim) as (session, order):
        if order is None or order.status not in ("AWAITING_PAYMENT", "PAID"):
            return "skipped"
        before = order.status
        changed = False
        for payment in payments:
            result, review = apply_payment(session, order, payment)
            changed |= result == "processed"
            if review is not None:
                reviews.append(review)
        if before != order.status:
            attempt = find_active_attempt(session, order.id)
            if attempt is not None and attempt.status == "LINKED":
                record = session.get_one(
                    IdempotencyKey, attempt.idempotency_key, with_for_update=True
                )
                record.status = "COMPLETED"
            provider_status = "captured"
        if not changed:
            return "unresolved" if order.status == "AWAITING_PAYMENT" else "skipped"
        repair = Repair(order.id, before, order.status, provider_status)
    repair.log()
    for review in reviews:
        log_additional_capture(review)
    return "repaired"


def _replay_inbox(engine: Engine) -> Iterator[Outcome]:
    with Session(engine) as session:
        linked_events = session.execute(
            select(WebhookEvent.razorpay_event_id, Order.id)
            .join(
                Order,
                Order.razorpay_order_id
                == WebhookEvent.payload["payload"]["payment"]["entity"][
                    "order_id"
                ].astext,
            )
            .where(WebhookEvent.processed_at.is_(None))
            .order_by(WebhookEvent.razorpay_event_id)
        ).all()
    for event_id, order_id in linked_events:
        set_order_id(order_id)
        with Session(engine) as session, session.begin():
            event = session.scalar(
                select(WebhookEvent)
                .where(
                    WebhookEvent.razorpay_event_id == event_id,
                    WebhookEvent.processed_at.is_(None),
                )
                .with_for_update(skip_locked=True)
            )
            if event is None:
                outcome = "skipped"
            else:
                order = session.get_one(Order, order_id, with_for_update=True)
                payment = parse_payment(event.payload)
                assert payment is not None
                before = order.status
                status, review = apply_payment(session, order, payment)
                event.processed_at = datetime.now(UTC)
                outcome = "repaired" if status == "processed" else "skipped"
                repair = Repair(order.id, before, order.status, payment.status.lower())
        if outcome == "repaired":
            repair.log()
            log_additional_capture(review)
        yield outcome


def reconcile_stale_awaiting_payment_orders(
    engine: Engine,
    provider: ReconciliationProvider | None,
    *,
    request_id: str | None = None,
) -> dict[str, int]:
    counts = {"scanned": 0, "repaired": 0, "skipped": 0, "unresolved": 0}
    cutoff = datetime.now(UTC) - STALE_AFTER
    with structlog.contextvars.bound_contextvars(request_id=request_id or str(uuid4())):
        with Session(engine) as session:
            order_ids = session.scalars(
                _eligible_orders(cutoff)
                .with_only_columns(Order.id)
                .order_by(Order.updated_at, Order.id)
            ).all()
        for order_id in order_ids:
            set_order_id(order_id)
            claim = _claim(engine, order_id, cutoff) if provider is not None else None
            if claim is None:
                outcome = "skipped"
            elif claim.recovery is not None:
                outcome = _recover(engine, provider, claim, claim.recovery)
            else:
                outcome = _reconcile_payments(engine, provider, claim)
            counts["scanned"] += 1
            counts[outcome] += 1
        set_order_id(None)
        for outcome in _replay_inbox(engine):
            counts["scanned"] += 1
            counts[outcome] += 1
        set_order_id(None)
    return counts


def run_scheduled_reconciliation(
    engine: Engine, provider: ReconciliationProvider | None
) -> dict[str, int]:
    request_id = str(uuid4())
    with log_context(request_id):
        try:
            return reconcile_stale_awaiting_payment_orders(
                engine, provider, request_id=request_id
            )
        except Exception as exc:  # noqa: BLE001 - scheduler error boundary
            log_failure("reconciliation_job_failed", exc)
    # Preserve the scheduler's failure signal without forwarding the exception.
    raise RuntimeError("Scheduled reconciliation failed")
