import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from app.logging import set_order_id
from app.models.payment import Order, ProviderPayment, WebhookEvent
from app.services.order_state import transition_order

logger = structlog.get_logger()

EVENT_STATUSES = {
    "payment.authorized": "AUTHORIZED",
    "payment.failed": "FAILED",
    "payment.captured": "CAPTURED",
}
PAYMENT_STATUS_RANK = {
    "CREATED": 0,
    "AUTHORIZED": 1,
    "FAILED": 2,
    "CAPTURED": 3,
    "REFUNDED": 4,
}


class MalformedWebhook(ValueError):
    pass


@dataclass(frozen=True)
class PaymentEvent:
    payment_id: str
    provider_order_id: str | None
    amount_paise: int
    currency: str
    status: str


def parse_payment(payload: dict) -> PaymentEvent | None:
    event_type = payload.get("event")
    if not isinstance(event_type, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,255}", event_type
    ):
        raise MalformedWebhook
    status = EVENT_STATUSES.get(event_type)
    if status is None:
        return None

    try:
        entity = payload["payload"]["payment"]["entity"]
    except (KeyError, TypeError):
        raise MalformedWebhook from None
    return parse_payment_entity(entity, status)


def parse_payment_entity(entity: dict, status: str) -> PaymentEvent:
    try:
        payment_id = entity["id"]
        order_id = entity["order_id"]
        amount = entity["amount"]
        currency = entity["currency"]
    except (KeyError, TypeError):
        raise MalformedWebhook from None

    if (
        not isinstance(payment_id, str)
        or not re.fullmatch(r"pay_[A-Za-z0-9]{1,128}", payment_id)
        or (
            order_id is not None
            and (
                not isinstance(order_id, str)
                or not re.fullmatch(r"order_[A-Za-z0-9]{1,128}", order_id)
            )
        )
        or type(amount) is not int
        or not 0 < amount < 2**63
        or not isinstance(currency, str)
        or not re.fullmatch(r"[A-Z]{3}", currency)
        or entity.get("status") != status.lower()
        or (status == "CAPTURED" and entity.get("captured", True) is not True)
    ):
        raise MalformedWebhook
    return PaymentEvent(payment_id, order_id, amount, currency, status)


def _upsert_payment(session: Session, order: Order, payment: PaymentEvent) -> bool:
    inserted = session.scalar(
        insert(ProviderPayment)
        .values(
            razorpay_payment_id=payment.payment_id,
            order_id=order.id,
            status=payment.status,
            amount_paise=payment.amount_paise,
            currency=payment.currency,
        )
        .on_conflict_do_nothing(index_elements=[ProviderPayment.razorpay_payment_id])
        .returning(ProviderPayment.razorpay_payment_id)
    )
    if inserted is not None:
        return True

    existing = session.get_one(
        ProviderPayment, payment.payment_id, with_for_update=True
    )
    if (
        existing.order_id != order.id
        or existing.amount_paise != payment.amount_paise
        or existing.currency != payment.currency
        or PAYMENT_STATUS_RANK[payment.status] <= PAYMENT_STATUS_RANK[existing.status]
    ):
        return False
    existing.status = payment.status
    existing.updated_at = datetime.now(UTC)
    return True


def _apply_payment(
    session: Session, payment: PaymentEvent | None
) -> tuple[str, UUID | None]:
    if payment is None or payment.provider_order_id is None:
        return "ignored", None

    order = session.scalar(
        select(Order)
        .where(Order.razorpay_order_id == payment.provider_order_id)
        .with_for_update()
    )
    if order is None:
        return "pending_link", None
    set_order_id(order.id)
    return apply_payment(session, order, payment)


def apply_payment(
    session: Session, order: Order, payment: PaymentEvent
) -> tuple[str, UUID | None]:
    if (
        order.razorpay_order_id != payment.provider_order_id
        or order.status not in ("AWAITING_PAYMENT", "PAID")
        or order.amount_paise != payment.amount_paise
        or order.currency != payment.currency
        or not _upsert_payment(session, order, payment)
    ):
        return "ignored", None
    if payment.status != "CAPTURED":
        return "processed", None
    if order.status == "PAID":
        review_order = (
            order.id if order.razorpay_payment_id != payment.payment_id else None
        )
        return "processed", review_order

    transition_order(
        session,
        order,
        "PAID",
        "provider_payment_captured",
        {"razorpay_payment_id": payment.payment_id},
    )
    order.razorpay_payment_id = payment.payment_id
    return "processed", None


def receive_event(engine: Engine, event_id: str, raw_body: bytes) -> str:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
        # Reject non-finite floats before sending the parsed value to JSONB.
        json.dumps(payload, allow_nan=False)
    except (ValueError, RecursionError):
        raise MalformedWebhook from None
    if not isinstance(payload, dict):
        raise MalformedWebhook
    payment = parse_payment(payload)

    with Session(engine) as session, session.begin():
        try:
            event = session.scalar(
                insert(WebhookEvent)
                .values(
                    razorpay_event_id=event_id,
                    event_type=payload["event"],
                    raw_body=raw_body,
                    payload=payload,
                )
                .on_conflict_do_nothing(index_elements=[WebhookEvent.razorpay_event_id])
                .returning(WebhookEvent)
            )
        except DataError:
            # JSONB rejects values such as escaped NUL and invalid surrogate pairs.
            raise MalformedWebhook from None
        if event is None:
            return "duplicate"

        status, review_order = _apply_payment(session, payment)
        if status != "pending_link":
            event.processed_at = datetime.now(UTC)

    log_additional_capture(review_order)
    return status


def log_additional_capture(order_id: UUID | None) -> None:
    if order_id is not None:
        logger.warning("additional_capture_manual_review", order_id=str(order_id))
