from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.models.payment import Order, StateTransition

ALLOWED_TRANSITIONS = {
    ("PENDING", "AWAITING_PAYMENT"),
    ("PENDING", "CANCELLED"),
    ("AWAITING_PAYMENT", "PAID"),
}


def can_transition(order: Order, to_status: str) -> bool:
    return (order.status, to_status) in ALLOWED_TRANSITIONS


def transition_order(
    session: Session, order: Order, to_status: str, reason: str, metadata: dict
) -> None:
    if order.status == to_status:
        return
    if not can_transition(order, to_status):
        raise ValueError("Illegal order transition")

    session.add(
        StateTransition(
            order_id=order.id,
            from_status=order.status,
            to_status=to_status,
            reason=reason,
            transition_metadata=metadata,
        )
    )
    order.status = to_status
    order.updated_at = datetime.now(UTC)
