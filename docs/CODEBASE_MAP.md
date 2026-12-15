## 1. One-paragraph purpose

`payments-service` is a Python/FastAPI service for creating and reading orders, initiating Razorpay payments, cancelling orders, receiving signed webhooks, and reconciling stale orders. It stores orders, payment attempts, idempotency responses, webhook events, provider payments, and state transitions in PostgreSQL. The optional scheduler and admin endpoint share a reconciliation job that recovers provider orders, checks for captures, and replays pending webhooks once their orders are linked.

## 2. Stack

- Python `>=3.11,<3.12`; FastAPI; Uvicorn.
- PostgreSQL 15; SQLAlchemy 2.0; Alembic; psycopg2-binary.
- Pydantic Settings; HTTPX; structlog; APScheduler 3.x for the optional reconciliation scheduler.
- Development/test dependencies: pytest and asgi-lifespan. The container uses `uv` with `uv.lock`.

## 3. Directory map

| Path | Purpose | Read-priority |
|---|---|---|
| `app/main.py` | ASGI app, lifespan setup, request logging, router and scheduler registration | HIGH |
| `app/routers/` | Health, order, cancellation, Razorpay webhook, and admin HTTP endpoints | HIGH |
| `app/services/` | Order/payment transactions, shared state transitions, idempotency, webhooks, and reconciliation | HIGH |
| `app/providers/` | Razorpay order, order lookup, and payment-list adapter | HIGH |
| `app/models/` | SQLAlchemy order, payment-attempt, provider-payment, idempotency, webhook, and transition tables | HIGH |
| `app/schemas/` | Request validation models | HIGH |
| `app/config.py`, `app/db.py`, `app/logging.py` | Settings, engine creation, logging setup | HIGH |
| `alembic/` | Migration environment and schema revisions | HIGH |
| `tests/` | Pytest coverage for health, orders, payments, provider, schema, webhooks, and reconciliation | HIGH |
| `compose.yaml`, `Dockerfile` | Local PostgreSQL/API/migration stack and runtime/test images | MED |
| `pyproject.toml`, `uv.lock`, `.env.example` | Dependencies, lockfile, and environment variable names, including reconciliation/admin settings | MED |
| `.github/workflows/` | PostgreSQL-backed CI | MED |
| `docs/` | Repository map | MED |
| `k6/`, `app/middleware/`, `app/utils/` | Placeholder directories; no implementation files found | LOW |

## 4. Entry points

| File | What it starts | Port/interface |
|---|---|---|
| `app/main.py` | ASGI app imported as `app.main:app`; lifespan configures settings, provider, and DB engine, registers routers, and starts/shuts down the optional scheduler | Uvicorn HTTP on port 8000 by default. Compose binds `127.0.0.1:${API_PORT:-8000}`. Routes: `GET /health`, `POST /orders`, `GET /orders/{id}`, `POST /orders/{id}/pay`, `POST /orders/{id}/cancel`, `POST /webhooks/razorpay`, `POST /admin/reconcile`. Scheduler runs every five minutes when `RECONCILIATION_ENABLED=true`. OpenAPI/docs routes are disabled. |
| `alembic/env.py` | Alembic migrations, for example `alembic upgrade head` | PostgreSQL via `DATABASE_URL`; no network listener |
| `tests/` | Pytest suite, run with `pytest` or Compose's `test` profile | Uses PostgreSQL; no listener |

There is no `__main__` entry point; the service starts through the ASGI import target.

## 5. The 10 files that matter most

1. `app/main.py` (111 lines). Wires the app, routers, and scheduler. Start with `create_app`.
2. `app/services/reconciliation.py` (452 lines). Claims stale orders, recovers orders by receipt, checks for captures, and replays pending webhooks. Start with `reconcile_stale_awaiting_payment_orders`.
3. `app/routers/orders.py` (106 lines). Validates HTTP requests and dispatches order creation, payment, cancellation, and reads. Start with `create_order`.
4. `app/services/payments.py` (224 lines). Reserves payment attempts, calls Razorpay, and finalizes the response under the order lock. Start with `pay_order`.
5. `app/services/webhooks.py` (210 lines). Parses events, deduplicates the inbox, and applies payment and order updates. Start with `receive_event`.
6. `app/routers/webhooks.py` (47 lines). Verifies signatures on raw bodies and returns webhook responses. Start with `razorpay_webhook`.
7. `app/routers/admin.py` (28 lines). Runs reconciliation on demand after checking the admin token. Start with `reconcile`.
8. `app/services/order_state.py` (36 lines). Enforces and records order transitions. Start with `transition_order`.
9. `app/models/payment.py` (169 lines). Defines the payment schema and persistence constraints. Start with `Order`.
10. `app/providers/razorpay.py` (163 lines). Creates provider orders, pages through receipt searches, and fetches an order's complete payment collection. Start with `RazorpayOrderProvider`.

## 6. Layering

- `app.main -> routers.admin, routers.health, routers.orders, routers.webhooks, services.reconciliation, providers, config, db, logging`
- `routers.admin -> services.reconciliation`
- `routers.orders -> services.orders, services.payments, services.idempotency, schemas`
- `routers.webhooks -> services.webhooks`
- `services.orders -> models, schemas, idempotency, order_state, services.payments.find_active_attempt`
- `services.payments -> models, provider, idempotency, order_state`
- `services.webhooks -> models, order_state`
- `services.reconciliation -> models, provider, services.payments, services.webhooks`
- `services.idempotency, services.order_state -> models`
- `providers, db -> config`; `alembic/env.py -> config, db, models`; `tests -> app modules`

Models depend only on SQLAlchemy and the Python standard library. Payment initiation and recovery call Razorpay between database transactions. Reconciliation checks lease ownership and expiry under the order lock before applying a result. The services share `link_provider_order` for linking and `apply_payment` for payment updates.

- **Receipt recovery.** Fetch All Orders uses `count` and `skip` with a fixed UTC window per scan. Only a complete scan with zero exact matches allows a create retry with the original receipt. Any retry rejection leaves the attempt `UNKNOWN` and the receipt reserved, blocking cancellation and a second payment attempt. A later scan can link a late success from an expired worker and preserve any cached `202` byte for byte.
- **`/pay` finalization.** `_finish_payment` returns a response already cached by a concurrent operation. A definite rejection returns `502` while the attempt is still `INITIATING`. Once reconciliation has marked it `UNKNOWN`, a rejection from the original call leaves it unresolved and caches `202` if a response is still missing.
- **Capture reconciliation.** The adapter fetches one complete order payments collection. Reconciliation validates every item and checks for duplicate IDs before applying payment writes. Verified pending webhooks replay after their provider order is linked.

## 7. Where to look for X

| Task | Files to open |
|---|---|
| Add or change an order endpoint | `app/routers/orders.py`, `app/schemas/order.py`, `app/services/orders.py` or `app/services/payments.py` |
| Change cancellation or legal state changes | `app/services/orders.py`, `app/services/order_state.py`, `tests/test_payments.py` |
| Change payment retries or provider outcomes | `app/services/payments.py`, `app/services/idempotency.py`, `app/providers/razorpay.py`, `tests/test_payments.py`, `tests/test_razorpay.py` |
| Change webhook signature, deduplication, or event application | `app/routers/webhooks.py`, `app/services/webhooks.py`, `app/models/payment.py`, `tests/test_webhooks.py` |
| Review critical webhook cases | `test_webhook_authenticates_exact_bytes_and_deduplicates_concurrently`, `test_failed_then_captured_same_payment_marks_order_paid`, `test_early_event_stays_durable_and_pending_for_m4`, `test_webhook_processing_rolls_back_entire_transaction_on_error` in `tests/test_webhooks.py` |
| Change scheduler or stale-order recovery | `app/main.py`, `app/config.py`, `app/services/reconciliation.py`, `tests/test_reconciliation.py` |
| Change manual admin reconciliation | `app/routers/admin.py`, `app/config.py`, `.env.example`, `app/services/reconciliation.py`, `tests/test_reconciliation.py` |
| Trace an expired worker or overlapping creates | `app/services/reconciliation.py` (`_recover`, `_leased_order`), `app/services/payments.py` (`_finish_payment`), `app/services/idempotency.py` (`resolve_operation`), `tests/test_reconciliation.py` |
| Change receipt pagination or payment collection validation | `app/services/reconciliation.py` (`_find_provider_order`, `_fetch_payments`), `app/providers/razorpay.py` (`list_orders`, `list_payments`), `tests/test_reconciliation.py`, `tests/test_razorpay.py` |
| Change pending webhook replay | `app/services/reconciliation.py`, `app/services/webhooks.py`, `tests/test_reconciliation.py` |
| Change persisted schema | `app/models/payment.py`, `alembic/versions/0001_initial_payment_schema.py`, `tests/test_schema.py` |
| Change settings, health, logging, or deployment | `app/config.py`, `app/routers/health.py`, `app/main.py`, `app/logging.py`, `.env.example`, `compose.yaml`, `.github/workflows/ci.yml` |
| Pick up the previous review | `SOLUTION.md` (M4 checkpoint, pre-M5 trace, §7), then the current source and regression tests above |

## 8. Unknowns / risks

- M3 webhooks are implemented: the route checks HMAC-SHA256 over the exact raw request bytes, caps bodies at 1 MiB, and requires one event ID; the service stores the event by ID, updates payment/order state transactionally, and leaves an unlinked event pending. `tests/test_webhooks.py` covers signature failure, concurrent duplicates, event ordering, early pending-link delivery, and rollback/retry.
- `POST /admin/reconcile` requires one matching `X-Admin-Token` and returns `scanned`, `repaired`, `skipped`, and `unresolved` counts. See `app/routers/admin.py` for the header check and `app/services/reconciliation.py` for what each count includes.
- `tests/test_reconciliation.py` covers both `/pay` and recovery response orders, rejection after lease takeover followed by late lookup and exact `202` replay, a capture in a 101-payment collection, and all-or-nothing validation. `tests/test_razorpay.py::test_reconciliation_adapter_paginates_receipt_search_only` checks the query parameters and collection response.
- Payments Engineer reported 116 full suite passes and 90 focused passes on isolated PostgreSQL 15.20 for the fixes. `SOLUTION.md` retains the earlier M4 and pre-M5 results. Hosted CI, real Razorpay test-account reconciliation, and real webhook delivery remain unverified.
- Order and health routes have no caller authentication by design; keep them behind a trusted caller. The webhook endpoint uses signature verification, and the admin route uses a separate token. The scheduled job is disabled by default.
