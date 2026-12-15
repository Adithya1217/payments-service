# Payments & Order Service Problem Brief

## The problem in one sentence

The existing `catalog-agent` is a catalog and AI-buyer demo, not a safe, durable payment service: it trusts a caller's price and has no reliable way to connect retries, provider events, and local order state.

## What existed

The source project was `../catalog-agent` (`Adithya1217/catalog-agent`, reviewed at commit `2c40006`, clean before review). It was left unchanged and is read-only reference material. The Phase 0 audit was committed at the repository root; its findings are now consolidated here. The audit was read-only; no tests were run.

- It used Python 3.14, synchronous FastAPI, SQLAlchemy 2, SQLite, the Razorpay Python SDK, and Gemini calls over HTTP.
- `payment.py` reads Razorpay credentials from environment variables, converts rupees to paise, creates provider orders, and polls for a captured payment.
- `models.py` had `Mandate`, `CatalogItem`, and `AuditLog`, but no durable order or payment entities. It created tables at startup rather than using migrations.
- `main.py` served catalog, negotiation, and payment routes. `demo_agent.py` let Gemini select tool calls. `negotiate.py` applied deterministic discounts and used Gemini to explain them. `audit.py` stored dashboard events.
- Payment confirmation polled Razorpay synchronously. There was no webhook flow.

## Why it cannot be the payment service

- **The amount can be changed by the caller.** `main.py:144-195` charged `agreed_price * quantity` without checking it against a saved quote or merchant price. `demo_agent.py:101-119` described the value as a per-item price, while `negotiate.py:41-61` returned an order total. Enriched catalog prices and categories could also come from Gemini (`run_enrichment.py:24-37`).
- **Mandates did not establish authority or available spend.** `payment.py:48-94` checked a per-call cap and category, but did not bind the mandate to an agent, enforce its status, or track reserved and spent amounts. `main.py:38-43` let write requests through if `API_KEY` was unset.
- **Payment state could not be recovered reliably.** There were no order/payment tables, idempotency keys, webhook signature verifier, or webhook event deduplication. `payment.py:100-113` sent no stable receipt. `checkout.py:82-97` guessed by scanning the latest ten provider orders and matching notes and time, so a timeout could leave an unknown or wrongly matched order.
- **Sensitive provider data could escape.** `payment.py:36-45` accepted any configured Razorpay key pair without a test-mode check. `main.py:231` returned the full provider payment object, which `demo_agent.py:249-250` could pass into Gemini's next turn. The public `/audit-log` route returned stored metadata (`main.py:238-255`).
- **Persistence and tests were too weak for payments.** `models.py:20-108` used SQLite and startup `create_all()` instead of migrations. The only test file covered five discount cases; CI ran that script and imported the app.
- **No tracked live credentials were found in the audit.** Keys were environment-based, `.env` was ignored, and `.env.example` was blank.

A small Razorpay client/order adapter may be reusable after its behavior is checked against the new service's tests. The mandate model should be reconsidered only after it has ownership, status, and spend-consumption rules.

## What the new service must solve

Build a separate service with server-controlled payment decisions and durable order/payment records. It must derive charges from saved server data, keep provider calls outside database transactions, safely handle retries and timeouts, verify and deduplicate webhooks, and reconcile local state against Razorpay.

The current design is an educational test-mode demo for a trusted caller. It has no product catalog or customer login, so its order endpoint accepts an amount from that trusted caller. It must not be exposed as a public customer API. A production version first needs authenticated merchant-side pricing and caller authorization.

All amounts are integer paise. An LLM may help interpret a request or explain a decision, but it must never choose the final amount, authorize a charge, or bypass order-state rules. Never use live Razorpay credentials.
