from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import structlog
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.payment import IdempotencyKey, Order, PaymentAttempt
from app.providers.razorpay import (
    OrderProvider,
    ProviderOrderRejected,
    ProviderOutcomeUnknown,
)
from app.services.idempotency import (
    ResponseData,
    claim_key,
    request_hash,
    resolve_operation,
    save_response,
)
from app.services.order_state import transition_order

logger = structlog.get_logger()
ACTIVE_ATTEMPT_STATUSES = ("INITIATING", "UNKNOWN", "LINKED")


def find_active_attempt(session: Session, order_id: UUID) -> PaymentAttempt | None:
    return session.scalars(
        select(PaymentAttempt).where(
            PaymentAttempt.order_id == order_id,
            PaymentAttempt.status.in_(ACTIVE_ATTEMPT_STATUSES),
        )
    ).one_or_none()


@dataclass(frozen=True)
class Reservation:
    attempt_id: UUID
    receipt: str
    amount_paise: int
    currency: str


def _linked_response(order: Order) -> ResponseData:
    return 201, {
        "id": str(order.id),
        "status": "AWAITING_PAYMENT",
        "razorpay_order_id": order.razorpay_order_id,
    }


def _reserve_payment(
    engine: Engine, order_id: UUID, key: str, *, provider_configured: bool
) -> Reservation | ResponseData:
    digest = request_hash(f"/orders/{order_id}/pay", {})
    with Session(engine) as session, session.begin():
        order = session.get(Order, order_id, with_for_update=True)
        record = claim_key(session, key, digest)
        if not isinstance(record, IdempotencyKey):
            return record

        if order is None:
            session.delete(record)
            return 404, {"error": "order_not_found"}

        active = find_active_attempt(session, order_id)
        if (
            order.status == "AWAITING_PAYMENT"
            and active is not None
            and active.status == "LINKED"
            and order.razorpay_order_id is not None
            and order.razorpay_order_id == active.razorpay_order_id
        ):
            return save_response(record, "COMPLETED", _linked_response(order))

        if order.status != "PENDING" or order.razorpay_order_id is not None:
            session.delete(record)
            return 409, {
                "error": "illegal_transition",
                "from": order.status,
                "to": "AWAITING_PAYMENT",
            }
        if active is not None:
            session.delete(record)
            return 409, {"error": "payment_attempt_in_flight"}
        if not provider_configured:
            session.delete(record)
            return 503, {"error": "provider_unavailable"}

        attempt_id = uuid4()
        receipt = f"rcpt_{attempt_id.hex}"
        now = datetime.now(UTC)
        session.add(
            PaymentAttempt(
                id=attempt_id,
                order_id=order_id,
                idempotency_key=key,
                receipt=receipt,
                status="INITIATING",
                created_at=now,
                updated_at=now,
            )
        )
        return Reservation(attempt_id, receipt, order.amount_paise, order.currency)


def link_provider_order(
    session: Session,
    order: Order,
    attempt: PaymentAttempt,
    record: IdempotencyKey,
    provider_id: str,
) -> ResponseData:
    if order.status != "PENDING" or order.razorpay_order_id is not None:
        raise SQLAlchemyError("Order state changed before provider linkage")
    attempt.status = "LINKED"
    attempt.razorpay_order_id = provider_id
    attempt.updated_at = datetime.now(UTC)
    attempt.last_error = None
    order.razorpay_order_id = provider_id
    transition_order(
        session,
        order,
        "AWAITING_PAYMENT",
        "provider_order_linked",
        {"payment_attempt_id": str(attempt.id)},
    )
    return resolve_operation(record, "COMPLETED", _linked_response(order))


def _finish_payment(
    engine: Engine,
    order_id: UUID,
    key: str,
    reservation: Reservation,
    *,
    provider_id: str | None = None,
    error: str | None = None,
) -> ResponseData:
    with Session(engine) as session, session.begin():
        order = session.get_one(Order, order_id, with_for_update=True)
        record = session.get_one(IdempotencyKey, key, with_for_update=True)
        # A failed commit can mean the connection was lost after PostgreSQL committed.
        if record.response_status is not None and record.response_body is not None:
            return record.response_status, record.response_body

        attempt = session.get_one(
            PaymentAttempt, reservation.attempt_id, with_for_update=True
        )
        # Once reconciliation has claimed the attempt, one rejected call cannot
        # settle the outcome of the shared receipt.
        if error == "provider_order_rejected" and attempt.status == "INITIATING":
            attempt.status = "FAILED"
            attempt.updated_at = datetime.now(UTC)
            attempt.last_error = error
            return save_response(record, "FAILED", (502, {"error": error}))

        if provider_id is None:
            attempt.status = "UNKNOWN"
            attempt.updated_at = datetime.now(UTC)
            attempt.last_error = (
                "provider_outcome_unknown"
                if error == "provider_order_rejected"
                else error
            )
            return save_response(
                record,
                "IN_PROGRESS",
                (
                    202,
                    {
                        "id": str(order_id),
                        "payment_attempt_id": str(attempt.id),
                        "status": "provider_outcome_unknown",
                        "status_url": f"/orders/{order_id}",
                    },
                ),
            )

        return link_provider_order(session, order, attempt, record, provider_id)


def pay_order(
    engine: Engine, provider: OrderProvider | None, order_id: UUID, key: str
) -> ResponseData:
    reservation = _reserve_payment(
        engine, order_id, key, provider_configured=provider is not None
    )
    if not isinstance(reservation, Reservation):
        return reservation
    assert provider is not None

    # The reservation session is closed before the provider call starts.
    try:
        provider_id = provider.create_order(
            amount_paise=reservation.amount_paise,
            currency=reservation.currency,
            receipt=reservation.receipt,
        )
    except ProviderOrderRejected:
        return _finish_payment(
            engine, order_id, key, reservation, error="provider_order_rejected"
        )
    except ProviderOutcomeUnknown:
        return _finish_payment(
            engine, order_id, key, reservation, error="provider_outcome_unknown"
        )

    try:
        return _finish_payment(
            engine, order_id, key, reservation, provider_id=provider_id
        )
    except SQLAlchemyError as exc:
        logger.error(
            "provider_order_link_failed",
            order_id=str(order_id),
            error_type=type(exc).__name__,
        )
        return _finish_payment(
            engine, order_id, key, reservation, error="provider_link_failed"
        )
