# Payments & Order Service Audit

Source reviewed: `../catalog-agent` (`Adithya1217/catalog-agent`, commit `2c40006`; clean before review). The source project was left unchanged. No tests were run for this read-only audit.

## Reusable Components

- `../catalog-agent/payment.py`: `get_client()` reads Razorpay keys from the environment; `create_order()` converts INR rupees to paise; `poll_payment_status()` fetches an order's payments and returns the first captured payment. This small provider adapter is the clearest salvageable code, subject to fresh API and failure-path tests.
- `../catalog-agent/models.py` has `Mandate`, `CatalogItem`, and `AuditLog`, but no order/payment models. No signature verifier exists; payment confirmation polls the provider.

## Current Architecture

Python 3.14, synchronous FastAPI handlers, SQLAlchemy 2, SQLite (`DB_PATH`), Razorpay's Python SDK, and Gemini calls over HTTP. `../catalog-agent/models.py` runs `Base.metadata.create_all()` at startup. `demo_agent.py` lets Gemini choose tool calls; `main.py` serves catalog, negotiation, and payment routes; `negotiate.py` applies deterministic discount rules and uses Gemini only to explain them; `payment.py` checks a mandate and calls Razorpay; `audit.py` stores dashboard events. Payment confirmation is a blocking poll, not a webhook flow.

## Weaknesses

- **Amount trust boundary:** `../catalog-agent/main.py:144-195` charges `agreed_price * quantity` without matching it to a saved quote or merchant price. `demo_agent.py:101-119` describes `agreed_price` as per-unit, but `negotiate.py:41-61` returns an order total. Gemini also supplies saved catalog prices/categories via `run_enrichment.py:24-37`.
- **Mandate/auth:** `payment.py:48-94` checks only a per-call cap and category; it does not bind the mandate to the agent, enforce status, or track spent/reserved amounts. `main.py:38-43` lets write requests through when `API_KEY` is unset.
- **Payment state/recovery:** no order/payment tables, idempotency, webhook route/signature verification, or webhook dedup. `payment.py:100-113` sends no stable receipt; `checkout.py:82-97` guesses by scanning the latest ten provider orders and matching notes/time. Provider timeouts can leave an unknown or wrongly matched order.
- **Data exposure/mode:** `payment.py:36-45` accepts any configured key pair without a test-mode check. `main.py:231` returns the full provider payment object, which `demo_agent.py:249-250` sends into Gemini's next turn; public `/audit-log` returns stored metadata (`main.py:238-255`).
- **Persistence/tests/secrets:** `models.py:20-108` uses SQLite and `create_all()` instead of migrations. The only test file has five discount-logic cases; CI runs that script and imports the app. No obvious live credentials were found in tracked source; keys are environment-based, `.env` is ignored, and `.env.example` is blank.

## Verdict

**REBUILD.** This repository is a catalog and AI-buyer demo, not a durable order/payment service. Its payment boundary trusts a caller-provided amount, while mandate checks do not establish ownership or remaining spend. Start a clean service with server-derived prices, explicit order/payment state, idempotency, authenticated webhooks, and reconciliation. Port only the Razorpay adapter after validating its behavior against the new service's tests.
