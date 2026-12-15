from uuid import UUID

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.logging import set_order_id
from app.models.payment import IdempotencyKey, Order, PaymentAttempt
from app.schemas.order import OrderCreate
from app.services.idempotency import (
    ResponseData,
    claim_key,
    request_hash,
    save_response,
)
from app.services.order_state import can_transition, transition_order
from app.services.payments import find_active_attempt


def order_fields(order: Order) -> dict:
    return {
        "id": str(order.id),
        "status": order.status,
        "amount_paise": order.amount_paise,
        "currency": order.currency,
        "customer_id": order.customer_id,
        "created_at": order.created_at.isoformat(),
    }


def create_order(engine: Engine, key: str, data: OrderCreate) -> ResponseData:
    values = data.model_dump()

    with Session(engine) as session, session.begin():
        record = claim_key(session, key, request_hash("/orders", values))
        if not isinstance(record, IdempotencyKey):
            return record

        order = Order(status="PENDING", **values)
        session.add(order)
        session.flush()
        set_order_id(order.id)
        return save_response(record, "COMPLETED", (201, order_fields(order)))


def cancel_order(engine: Engine, order_id: UUID, key: str) -> ResponseData:
    digest = request_hash(f"/orders/{order_id}/cancel", {})
    with Session(engine) as session, session.begin():
        order = session.get(Order, order_id, with_for_update=True)
        record = claim_key(session, key, digest)
        if not isinstance(record, IdempotencyKey):
            return record

        if order is None:
            session.delete(record)
            return 404, {"error": "order_not_found"}
        if find_active_attempt(session, order_id) is not None:
            session.delete(record)
            return 409, {"error": "payment_attempt_unresolved"}
        if not can_transition(order, "CANCELLED"):
            session.delete(record)
            return 409, {
                "error": "illegal_transition",
                "from": order.status,
                "to": "CANCELLED",
            }

        transition_order(session, order, "CANCELLED", "order_cancelled", {})
        return save_response(
            record, "COMPLETED", (200, {"id": str(order_id), "status": order.status})
        )


def get_order(engine: Engine, order_id: UUID) -> dict | None:
    latest_attempt = (
        select(PaymentAttempt.id)
        .where(PaymentAttempt.order_id == Order.id)
        .order_by(PaymentAttempt.created_at.desc(), PaymentAttempt.id.desc())
        .limit(1)
        .correlate(Order)
        .scalar_subquery()
    )
    statement = (
        select(Order, PaymentAttempt)
        .outerjoin(PaymentAttempt, PaymentAttempt.id == latest_attempt)
        .where(Order.id == order_id)
    )
    with Session(engine) as session:
        result = session.execute(statement).one_or_none()
        if result is None:
            return None
        order, attempt = result
        body = order_fields(order)
        body["updated_at"] = order.updated_at.isoformat()
        if attempt is not None:
            body["latest_payment_attempt"] = {
                "id": str(attempt.id),
                "status": attempt.status,
                "razorpay_order_id": attempt.razorpay_order_id,
            }
        return body
