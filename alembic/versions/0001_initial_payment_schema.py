"""initial payment schema

Revision ID: 0001
Revises:
Create Date: 2026-12-09 19:44:12.470280

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_body", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('IN_PROGRESS','COMPLETED','FAILED')",
            name="ck_idempotency_keys_status",
        ),
        sa.CheckConstraint(
            "length(request_hash) = 64", name="ck_idempotency_keys_hash"
        ),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(
        "ix_idempotency_keys_created", "idempotency_keys", ["created_at"], unique=False
    )
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), server_default="INR", nullable=False),
        sa.Column("customer_id", sa.Text(), nullable=False),
        sa.Column("razorpay_order_id", sa.Text(), nullable=True),
        sa.Column("razorpay_payment_id", sa.Text(), nullable=True),
        sa.Column("reconciliation_lease_owner", sa.Text(), nullable=True),
        sa.Column(
            "reconciliation_lease_until", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("currency = 'INR'", name="ck_orders_currency"),
        sa.CheckConstraint(
            "status IN ('PENDING','AWAITING_PAYMENT','AUTHORIZED','PAID','FAILED','CANCELLED','REFUNDED')",
            name="ck_orders_status",
        ),
        sa.CheckConstraint("amount_paise > 0", name="ck_orders_amount_paise"),
        sa.CheckConstraint(
            "length(trim(customer_id)) > 0", name="ck_orders_customer_id"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("razorpay_order_id"),
        sa.UniqueConstraint("razorpay_payment_id"),
    )
    op.create_index(
        "ix_orders_status_updated", "orders", ["status", "updated_at"], unique=False
    )
    op.create_table(
        "webhook_events",
        sa.Column("razorpay_event_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("raw_body", sa.LargeBinary(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("razorpay_event_id"),
    )
    op.create_index(
        "ix_webhook_events_unprocessed",
        "webhook_events",
        ["processed_at"],
        unique=False,
        postgresql_where=sa.text("processed_at IS NULL"),
    )
    op.create_table(
        "payment_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("receipt", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("razorpay_order_id", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('INITIATING','UNKNOWN','LINKED','FAILED','CANCELLED')",
            name="ck_payment_attempts_status",
        ),
        sa.CheckConstraint("length(receipt) <= 40", name="ck_payment_attempts_receipt"),
        sa.ForeignKeyConstraint(["idempotency_key"], ["idempotency_keys.key"]),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("razorpay_order_id"),
        sa.UniqueConstraint("receipt"),
    )
    op.create_index(
        "ix_payment_attempts_status_updated",
        "payment_attempts",
        ["status", "updated_at"],
        unique=False,
    )
    op.create_index(
        "uq_payment_attempt_active_order",
        "payment_attempts",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('INITIATING','UNKNOWN','LINKED')"),
    )
    op.create_table(
        "provider_payments",
        sa.Column("razorpay_payment_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("currency = 'INR'", name="ck_provider_payments_currency"),
        sa.CheckConstraint(
            "status IN ('CREATED','AUTHORIZED','FAILED','CAPTURED','REFUNDED')",
            name="ck_provider_payments_status",
        ),
        sa.CheckConstraint(
            "amount_paise > 0", name="ck_provider_payments_amount_paise"
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.PrimaryKeyConstraint("razorpay_payment_id"),
    )
    op.create_index(
        "ix_provider_payments_order_status",
        "provider_payments",
        ["order_id", "status"],
        unique=False,
    )
    op.create_table(
        "state_transitions",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=False),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_state_transitions_order_created",
        "state_transitions",
        ["order_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("state_transitions")
    op.drop_table("provider_payments")
    op.drop_table("payment_attempts")
    op.drop_table("webhook_events")
    op.drop_table("orders")
    op.drop_table("idempotency_keys")
