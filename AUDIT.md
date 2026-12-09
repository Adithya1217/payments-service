# Payments & Order Service Audit

Source reviewed: `../catalog-agent` (`Adithya1217/catalog-agent`, commit `2c40006`; clean before review). The source project was left unchanged. No tests were run for this read-only audit.

## Reusable Components

- `payment.py`: `get_client()` builds the Razorpay client from environment variables; `create_order()` creates INR orders and converts rupees to paise; `poll_payment_status()` fetches an order's payments and returns a captured payment. This provider adapter is the clearest salvageable code, subject to fresh API and failure-path tests.
- `models.py`: `Mandate` is a useful starting concept, and `AuditLog` plus `audit.py` provide a basic event trail. There are no order or payment models and no Razorpay signature-verification function.

## Current Architecture

Python 3.14, synchronous FastAPI handlers, SQLAlchemy 2, SQLite (`DB_PATH`), Razorpay's Python SDK, and Gemini calls over HTTP. `models.py` creates tables with `Base.metadata.create_all()` at startup. `demo_agent.py` lets Gemini choose tool calls; `main.py` serves catalog, negotiation, and payment routes; `negotiate.py` applies deterministic discount rules and uses Gemini only to explain them; `payment.py` checks a mandate and calls Razorpay; `audit.py` stores dashboard events. Payment confirmation is a blocking poll, not a webhook flow.

## Weaknesses

- `POST /payment` calculates the charge from caller-supplied `agreed_price * quantity` and does not compare it with the catalog price or a stored negotiation result. The LLM does not hold Razorpay credentials, but the buyer agent chooses the payment tool call and supplies the price the server charges.
- Mandate checks do not bind the mandate to the supplied agent, enforce mandate status, or track cumulative spend. `API_KEY` is optional; when unset, the write routes are open.
- No durable order/payment state, idempotency keys, Alembic migrations, webhook endpoint, webhook signature verification, or event deduplication. A timeout around provider creation can leave an order whose state the app cannot recover reliably.
- SQLite and startup `create_all()` replace Postgres and migrations. The only test file covers five discount-logic cases; CI runs that script and imports the app, with no endpoint, database, or provider-flow tests.
- No obvious live credentials were found in tracked source. Keys are read from environment variables, `.env` is ignored, and `.env.example` contains blank placeholders.

## Verdict

**REBUILD.** This repository is a catalog and AI-buyer demo, not a durable order/payment service. The payment boundary trusts a caller-provided amount, while the existing mandate checks do not establish ownership or remaining spend. Start a clean service with server-derived prices, explicit order/payment state, idempotency, authenticated webhooks, and reconciliation. Port only the Razorpay adapter after validating its behavior against the new service's tests.
