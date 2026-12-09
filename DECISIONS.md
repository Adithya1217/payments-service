# Decisions

## D-001 — Rebuild the payment service

**Decision:** `REBUILD` as a separate service.

**Evidence:** The source repository is a merchant catalog and AI-buyer demo. It has no persistent order/payment models, migrations, idempotency, webhook verification, or event deduplication. Its payment route accepts `agreed_price` from the caller and uses it directly to calculate the provider charge. The mandate checks are not bound to an agent or remaining balance.

**Reuse:** Port only the small Razorpay client/order adapter after validating provider behavior and failure handling. Reconsider the mandate model only after adding ownership, status, and spend-consumption semantics.

## D-002 — Keep the source repository read-only

`../catalog-agent` is reference material. The new service lives in this repository so payment state and security boundaries can be designed cleanly.

## D-003 — Temporary Codex fallback for all project roles

The initial Claude and Gemini assignments failed because their runtimes required account setup. The ChatGPT Plan catalog had no selectable model. Codex was used temporarily while a free provider was evaluated. This fallback is superseded by D-004 for Architect and Reviewer; Engineer remains on Codex `gpt-6.2-sol` at high effort.

## D-004 — Free DeepSeek Flash for explanation and verification

**Decision:** Set Payments Architect to OpenCode `opencode/deepseek-v4.1-flash-free` at low variant and Payments Reviewer to the same model at high variant. Keep Payments Engineer on Codex `gpt-6.2-sol` at high effort for implementation and tests.

**Reason:** The user requested free models, specifically asked about DeepSeek Flash for inference, and wants to conserve usage without downgrading the coding role. OpenCode's Console catalog lists DeepSeek V4.1 Flash Free at no input or output price, currently for a limited time. The team model catalog lists a 200,000-token context window. This is a model-selection choice, not a claim of equivalent quality to the prior verifier model. OpenCode Go is a separate paid subscription, so do not subscribe or use paid endpoints for this project.

**Status:** The model defaults were applied. OpenCode provider setup and a successful invocation are still pending, so this choice is not yet runtime-verified. Use only the free Console model path; if setup requires a paid Go plan, leave it and use another no-cost route. Existing threads keep their prior model; future or newly opened threads use these defaults.

**Source:** [OpenCode Console model pricing and free-model terms](https://opencode.ai/docs/console/models/); [OpenCode Go subscription pricing](https://opencode.ai/docs/console/go/).

## D-005 — Treat provider payment failures as non-terminal

**Decision:** Track Razorpay payment entities by provider payment ID. A verified `payment.failed` updates that payment row but leaves its order `AWAITING_PAYMENT`; a verified capture advances the payment row and order even when a failed event arrived first. A captured payment and a `PAID` order cannot be downgraded by delayed failed or authorized events. The order `FAILED` state has no v1 transition until an explicit expiry policy is designed.

**Reason:** Razorpay documents a failed event followed by a captured event for the same transaction and warns that webhook delivery order is not guaranteed. A single failed event therefore cannot represent a terminal order outcome.

**Related design rules:** `/pay` and `/cancel` take the same order-row lock; cancellation is rejected while create outcome is `INITIATING` or `UNKNOWN`. If `/pay` returns `202`, its status and body are saved before sending and remain immutable for all same-key replays; reconciliation changes operation status while the order GET endpoint exposes current state. Receipt recovery uses the exact receipt filter, a fixed time window, full pagination, and the same receipt on retries; provider duplicate-receipt rejection is the final duplicate-creation guard.

**Source:** [Razorpay payment webhook events](https://github.com/razorpay/markdown-docs/blob/master/webhooks/payments.md); [webhook ordering](https://github.com/razorpay/markdown-docs/blob/master/webhooks/validate-test.md); [Fetch All Orders](https://github.com/razorpay/markdown-docs/blob/master/api/orders/fetch-all.md).
