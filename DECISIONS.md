# Decisions

## D-001 — Rebuild the payment service

**Decision:** `REBUILD` as a separate service.

**Evidence:** The source repository is a merchant catalog and AI-buyer demo. It has no persistent order/payment models, migrations, idempotency, webhook verification, or event deduplication. Its payment route accepts `agreed_price` from the caller and uses it directly to calculate the provider charge. The mandate checks are not bound to an agent or remaining balance.

**Reuse:** Port only the small Razorpay client/order adapter after validating provider behavior and failure handling. Reconsider the mandate model only after adding ownership, status, and spend-consumption semantics.

## D-002 — Keep the source repository read-only

`../catalog-agent` is reference material. The new service lives in this repository so payment state and security boundaries can be designed cleanly.
