# Decisions

## D-001 — Rebuild the payment service

**Decision:** `REBUILD` as a separate service.

**Evidence:** The source repository is a merchant catalog and AI-buyer demo. It has no persistent order/payment models, migrations, idempotency, webhook verification, or event deduplication. Its payment route accepts `agreed_price` from the caller and uses it directly to calculate the provider charge. The mandate checks are not bound to an agent or remaining balance.

**Reuse:** Port only the small Razorpay client/order adapter after validating provider behavior and failure handling. Reconsider the mandate model only after adding ownership, status, and spend-consumption semantics.

## D-002 — Keep the source repository read-only

`../catalog-agent` is reference material. The new service lives in this repository so payment state and security boundaries can be designed cleanly.

## D-003 — Three project roles use the available Codex models

The initial Claude and Gemini assignments failed because their runtimes required account setup. The user asked for free models or ChatGPT. The listed free OpenCode models still reported that setup was needed, and the ChatGPT Plan catalog had no selectable model, so the three roles were assigned existing Codex models: Architect `gpt-6-luna` at low effort, Reviewer `gpt-6.2-astra` at high effort, and Engineer `gpt-6.2-sol` at high effort. The model selection is applied; the updated Architect and Reviewer invocations still need a successful run.
