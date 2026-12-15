# Payments & Order Service Solution and Work Log

## The project in plain language

- **What existed:** `catalog-agent` was a small catalog and AI-buyer demo. It could call Razorpay, but it trusted a caller-provided price and had no durable payment recovery.
- **The goal:** build a separate, test-mode service that stores orders and payment attempts, creates Razorpay orders safely, verifies provider events, and repairs missed or timed-out work.
- **What exists now:** The FastAPI service creates pending orders, creates and links Razorpay orders in test mode, cancels eligible pending orders, processes signed payment events, and reconciles uncertain creates and missed captures. Order reads return the latest payment attempt. Order creation, payment and cancellation save responses for idempotent retries.
- **Where to pick up the work:** M4 through M6 passed local review, and M7 passed its local deployment rehearsal. The deployment checklist covers the hosted checks for the test-mode demo.

## Work log

### Phase 0: audit, complete

The source `../catalog-agent` was inspected read-only. The verdict was **REBUILD**: it is a catalog and AI-buyer demo rather than a durable order/payment service. The audit identified caller-controlled prices, incomplete mandate checks, no durable payment recovery, sensitive provider data exposure, and weak persistence/testing for payment work. The findings and reusable adapter are summarized in [PROBLEM.md](PROBLEM.md).

### Phase 1: architecture, written and reviewed

The design was drafted in commit `4894cf9`, then corrected in commit `1b5858a`. The independent review passed the four material recovery fixes below, then found a medium documentation gap: the schema used JSONB while the text claimed exact webhook-body retention. The correction adds durable raw-byte storage and specifies HMAC verification before parsing. Payments Reviewer independently passed the correction on 9 December 2026 and cleared the Phase 1 gate. Signed but malformed JSON receives a 400 before storage under the current design.

1. **A failure event can be followed by a capture.** Razorpay may deliver `payment.failed` and later `payment.captured` for the same payment, and delivery order is not guaranteed. The design tracks each provider payment ID. A failed event updates that payment only; a verified capture can still mark the order paid, and later failure/authorization events cannot downgrade a capture.
2. **A timed-out `/pay` must replay the same answer.** If the service returns `202` because Razorpay's result is unknown, it saves that exact status and body first. A same-key retry keeps replaying that `202`, even after recovery. The order GET path reports current state. Reconciliation updates operation status atomically without rewriting the saved response.
3. **Cancel and pay must serialize.** Both lock the order row first. Cancellation is rejected while an `INITIATING`, `UNKNOWN`, or `LINKED` payment attempt is active. If cancellation wins first, pay sees the cancelled order and does not call Razorpay.
4. **Receipt recovery must be complete before retrying.** Recovery uses the exact receipt filter and fixed time bounds, asks for pages of up to 100, and continues until a short page proves the scan is complete. An incomplete search stays `UNKNOWN`. A completed empty search retries creation with the same unique receipt; duplicate rejection triggers another lookup with backoff.

The selected architecture also defines payment/order tables, state transitions, webhook signature checks and deduplication, endpoint contracts, reconciliation, and planned reliability tests. The checkpoint for each milestone records the tests that have run.

### Phase 2 foundation checkpoint

Compose starts PostgreSQL 15 and runs Alembic revision `0001`. The API starts after that migration succeeds. The migration creates the six tables in §2, including the index that permits only one active payment attempt per order and the separate byte and JSON columns for webhook data. The foundation introduced `GET /health`, which checks PostgreSQL with `SELECT 1` and returns `200` or `503`. Application logs record the request ID, route template, response status, and duration as JSON. The same request ID is in the response header.

| Area | Files |
|---|---|
| API, settings and logging | `app/main.py`, `app/config.py`, `app/db.py`, `app/logging.py`, `app/routers/health.py` |
| Database schema and migration | `app/models/payment.py`, `alembic.ini`, `alembic/env.py`, `alembic/script.py.mako`, `alembic/versions/0001_initial_payment_schema.py` |
| Local runtime and dependencies | `Dockerfile`, `compose.yaml`, `.dockerignore`, `.env.example`, `pyproject.toml`, `uv.lock` |
| Tests and CI | `tests/test_health.py`, `tests/test_schema.py`, `.github/workflows/ci.yml` |
| Project checkpoint | `SOLUTION.md` |

**Local checks on 9 December 2026**

- `docker compose config --quiet` and `docker compose up --build --wait --wait-timeout 90` passed on PostgreSQL 15.20. `docker compose exec -T api alembic current` printed `0001 (head)`, and `docker compose exec -T api alembic check` found no schema changes.
- `docker compose --profile test run --build --rm test` passed all four tests. They cover health, JSON log and response request IDs, safe error handling, exact webhook byte retention, and active-attempt uniqueness.
- Live HTTP checks across `docker compose stop db` and `docker compose up --wait --wait-timeout 60 db` returned `200 → 503 → 200` with the documented response bodies.
- `docker compose run --rm --no-deps migrate alembic downgrade base` removed all six service tables in a disposable database. The same command with `upgrade head` recreated all six. `alembic check` then passed again. `uv run --locked alembic upgrade head --sql` rendered the initial SQL without a database connection.
- `uvx ruff check app alembic tests`, `uvx ruff format --check app alembic tests`, and `actionlint -color=false .github/workflows/ci.yml` passed. The Compose commands used an isolated project and a randomly generated local database password.

**Run it locally**

From the project root, create a local `.env` once. The following command preserves an existing `.env`. The checked-in `.env.example` keeps all values blank. PostgreSQL stays inside Compose, and the API binds to your loopback address.

```sh
(
  umask 077
  set -C
  password="$(openssl rand -hex 24)"
  printf 'POSTGRES_PASSWORD=%s\nDATABASE_URL=postgresql+psycopg2://payments:%s@db:5432/payments\n' \
    "$password" "$password" > .env
)
docker compose up --build --wait --wait-timeout 90
curl -fsS http://127.0.0.1:8000/health
docker compose --profile test run --build --rm test
docker compose down
```

### M1 order creation and idempotency checkpoint

1. Added `POST /orders` with strict INR and integer-paise validation. It hashes the method, path, and canonical JSON. PostgreSQL saves the idempotency key, order, and cached `201` together. Same-key retries with the same validated body return byte-identical JSON, including after the order changes. A different valid body with the same key returns `422`.
2. Added read-only `GET /orders/{id}`. It reads the current order and its latest payment attempt in one database query and returns only the fields in §6.
3. Checked validation, lookup, replay across app instances, a failed cache write followed by a successful retry, and 100 concurrent requests against PostgreSQL 15.20. The concurrent case returned 100 byte-identical `201` responses and left one order and one completed key.

| Area | Files |
|---|---|
| API, validation and database transactions | `app/main.py`, `app/routers/orders.py`, `app/schemas/order.py`, `app/services/orders.py` |
| Tests | `tests/conftest.py`, `tests/test_health.py`, `tests/test_orders.py` |
| Checkpoint | `SOLUTION.md` |

**Local checks on 10 December 2026**

- `docker compose --profile test run --build --rm test` passed all 26 tests. `docker compose --profile test run --rm --no-deps test pytest -q -p no:cacheprovider tests/test_orders.py::test_100_concurrent_requests_create_one_order` passed on a separate run.
- `docker compose run --rm --no-deps migrate alembic current` reported `0001 (head)`. The same command with `alembic check` found no new upgrade operations. The test stack used a fresh database with an ephemeral local password and was removed after verification.
- `docker compose up --build --wait --wait-timeout 90` started a separate smoke-test stack. A Python HTTP client run with `docker compose exec -T api python -` received `201` on create, an identical `201` body on replay with reordered JSON, and `200` on read. The smoke-test stack was removed afterward.
- `uvx --offline ruff check app alembic tests` and `uvx --offline ruff format --check app alembic tests` passed.

**Handoff.** M1 has no manual verification gate. Hosted CI awaits its first run. The next payment milestone must verify that it reads amount and currency from the saved order, reserves the attempt before contacting Razorpay, and uses test-mode credentials for any live provider check. Pay, cancel, webhooks, reconciliation, and load benchmarks remain pending.

### M2 persisted-order payment checkpoint

1. Read the Phase 1 contract and reused revision `0001`, including its unique active-attempt index. The new `POST /orders/{id}/pay` takes an empty body and a required idempotency key. It locks the order, reads its saved amount and currency, and commits the key, attempt, and stable receipt before the provider call.
2. Added the test-mode Razorpay Orders adapter. The API starts with blank credentials and returns `503 provider_unavailable` for a new provider operation until a complete test-mode key pair is configured. Compose passes the optional pair to the API. The adapter accepts only provider responses with the expected receipt, amount, currency, and a valid order ID. It treats recognized validation and authentication failures as definite rejections. Duplicate receipts, timeouts, and other uncertain responses keep the original receipt and leave the attempt unresolved. [Razorpay Create Order reference](https://razorpay.com/docs/api/orders/create)
3. Verified linking and response caching, rollback on a failed link write, recovery-state replay, and concurrent same-key and different-key requests. A successful link writes one status transition and caches the `201` in the same transaction. A definite rejection caches `502`; a failed link or an uncertain provider outcome caches `202` if PostgreSQL is reachable. An unresolved attempt blocks a second create. `GET /orders/{id}` shows the latest attempt throughout.

| Area | Files |
|---|---|
| API and transactions | `app/main.py`, `app/routers/orders.py`, `app/services/orders.py`, `app/services/idempotency.py`, `app/services/payments.py` |
| Provider and configuration | `app/providers/razorpay.py`, `app/config.py`, `.env.example`, `compose.yaml`, `pyproject.toml`, `uv.lock` |
| Tests | `tests/test_payments.py`, `tests/test_razorpay.py` |
| Checkpoint and contract | `SOLUTION.md` |

**Local checks on 10 December 2026**

- `docker compose --profile test run --build --rm --no-deps test` passed all 56 tests against PostgreSQL 15.20. `docker compose --profile test run --rm --no-deps test pytest -q -p no:cacheprovider tests/test_payments.py tests/test_razorpay.py` passed all 30 focused tests separately. The provider tests used an injected fake or HTTP mock.
- `docker compose config --quiet` and `docker compose up --build --wait --wait-timeout 90` passed. `docker compose exec -T api alembic current` reported `0001 (head)`, and `docker compose exec -T api alembic check` found no new upgrade operations. The commands used a disposable Compose project with a temporary environment file.
- After rebuilding the runtime, a local HTTP smoke test with blank credentials returned `201` on create, `503 provider_unavailable` on pay, and `200 PENDING` on read with no attempt.
- `uvx --offline ruff check app alembic tests`, `uvx --offline ruff format --check app alembic tests`, `uv lock --offline --check`, and `git diff --check` passed.

**Handoff.** M2 has no manual gate for starting M3. The next milestone should test cancellation against the order lock and verify signed webhook processing against a linked provider order. Receipt lookup and orphan recovery are deferred to reconciliation. If the process exits before saving a first response, the durable attempt stays reserved and same-key calls get `409 idempotency_request_in_flight` until recovery. An actual Razorpay test-account call and hosted CI remain unverified.

### M3 cancellation and webhook checkpoint

1. Checked the consolidated phase queue and M2 handoff. The queue defines Phases 0 through 2. The next documented build milestone is M3 cancellation and signed webhooks. Section 6 assigns reconciliation and its admin endpoint to M4.
2. Added cancellation using the same order lock as `/pay`. A successful cancellation writes the state transition and cached `200` in one transaction. Active attempts return `409 payment_attempt_unresolved`.
3. Added raw-body HMAC verification, durable event deduplication, and payment-state updates under the order lock. Ready-to-apply events commit the inbox marker, payment update, and any order transition together. Events awaiting a provider-order link remain in the inbox for M4. [Razorpay webhook validation](https://razorpay.com/docs/webhooks/validate-test), [Razorpay payment events](https://razorpay.com/docs/webhooks/payments)
4. Checked both outcomes of the pay/cancel race. The pay winner linked one provider order. The cancel winner made zero provider calls. Twenty concurrent webhook deliveries produced one applied capture and 19 duplicate acknowledgements. Verified failure followed by capture, protection against delayed failures and authorizations, the second-capture manual-review log, early-event retention during provider creation, and atomic rollback followed by a successful delivery retry.

| Area | Files |
|---|---|
| Routes and startup | `app/main.py`, `app/routers/orders.py`, `app/routers/webhooks.py` |
| Order and payment transactions | `app/services/order_state.py`, `app/services/orders.py`, `app/services/payments.py`, `app/services/webhooks.py` |
| Configuration | `app/config.py`, `.env.example`, `compose.yaml` |
| Tests | `tests/test_payments.py`, `tests/test_webhooks.py` |
| Checkpoint and contract | `SOLUTION.md` |

**Local checks**

Compose commands used `--env-file <temporary env file> -p payments-m3` after `docker compose`. The temporary environment contained a random local PostgreSQL password and blank Razorpay settings. The PostgreSQL version was 15.20, measured with `docker compose exec -T db psql -U payments -d payments -Atc 'SHOW server_version'`.

- `docker compose --profile test run --build --rm --no-deps test` passed **80 tests**.
- `docker compose --profile test run --rm --no-deps test pytest -q -p no:cacheprovider tests/test_webhooks.py tests/test_payments.py::test_cancel_replays_and_validates_keys tests/test_payments.py::test_cancel_rejects_linked_payment_attempt tests/test_payments.py::test_pay_cancel_race_has_one_winner_and_no_orphan_provider_order` passed **24 M3 cases** separately.
- `docker compose config --quiet` and `docker compose up --build --wait --wait-timeout 90 db migrate` passed. `docker compose run --rm --no-deps migrate alembic current` reported `0001 (head)`. `docker compose run --rm --no-deps migrate alembic check` reported no new upgrade operations.
- `API_PORT=0 docker compose up --build --wait --wait-timeout 90 api` started the API on a disposable port. The smoke check via `docker compose exec -T api python -` returned health `200`, create `201`, cancellation `200` with a byte-identical replay, pay `409` after cancellation, read `200 CANCELLED`, and webhook `400 invalid_signature` with blank credentials.
- `uvx --offline ruff check app alembic tests`, `uvx --offline ruff format --check app alembic tests`, `uv lock --offline --check`, and `git diff --check` passed.

**Handoff.** M3 requires no manual check before M4. M4 needs to process persisted pending webhooks after linkage, recover stale `INITIATING` and `UNKNOWN` attempts, handle missing captures, and prove recovery preserves an already cached `202` byte for byte. Hosted CI, real test-account calls, and Razorpay webhook delivery are unverified. The pre-existing untracked `docs/CODEBASE_MAP.md` was preserved, so the working tree contains three Markdown files.

### M4 reconciliation checkpoint

1. Added one reconciliation function for the five-minute APScheduler job and `POST /admin/reconcile`. Scheduled runs default off. The admin endpoint requires one valid `X-Admin-Token` matching `ADMIN_TOKEN` and returns `401 invalid_admin_token` for missing, incorrect, duplicate, or unconfigured tokens.
2. Stale provider creates use fixed UTC receipt bounds and pages of 100. A unique matching order links atomically. A fully read scan with zero exact matches permits a same-receipt create. Incomplete, inconsistent, or ambiguous scans leave the attempt unresolved. A duplicate rejection stays unknown and backs off until the attempt is stale again. Resolved operations retain a previously cached `202` byte for byte, or cache `201` or `502` if no first response was saved.
3. Stale linked orders and stale create attempts use a two-minute lease. Provider calls run between transactions. Reconciliation validates the fetched provider order and all payment pages before applying changes. Captures win over failed or authorized payments, and a failed payment leaves the order awaiting payment. Recovery also replays verified inbox rows once their link exists. Repairs emit JSON INFO events after commit.
4. A row is stale after ten minutes. Each lookup reads up to 20 pages before treating coverage as incomplete. Admin counts cover eligible order rows and linked, unprocessed inbox rows. A committed payment-row update counts as repaired even when the order stays awaiting payment. Work held by another lease or unavailable without provider configuration counts as skipped.

| Area | Files |
|---|---|
| Startup and admin | `app/main.py`, `app/routers/admin.py`, `app/config.py` |
| Provider reads and repair transactions | `app/providers/razorpay.py`, `app/services/reconciliation.py`, `app/services/idempotency.py`, `app/services/payments.py`, `app/services/webhooks.py` |
| Dependencies and Compose | `.env.example`, `compose.yaml`, `pyproject.toml`, `uv.lock` |
| Tests and checkpoint | `tests/test_reconciliation.py`, `tests/test_razorpay.py`, `SOLUTION.md` |

**Local checks on 12 December 2026**

Compose commands used `--env-file <temporary env file> -p payments-m4` after `docker compose`. The file used an ephemeral local database password and blank Razorpay settings. The HTTP smoke used a generated admin token supplied through the environment.

- `docker compose up -d --wait db` started PostgreSQL. `docker compose exec -T db psql -U payments -d payments -Atc 'SHOW server_version'` reported 15.20.
- `docker compose run --build --rm --no-deps migrate` applied the schema. `docker compose run --rm --no-deps migrate alembic current` reported `0001 (head)`. `docker compose run --rm --no-deps migrate alembic check` found no new upgrade operations.
- `docker compose --profile test run --build --rm --no-deps test pytest -q -p no:cacheprovider tests/test_reconciliation.py tests/test_razorpay.py` passed all 53 selected tests. `docker compose --profile test run --rm --no-deps test pytest -q -p no:cacheprovider tests/test_reconciliation.py` passed the 29 reconciliation tests separately. Both required tests ran against PostgreSQL. The tests exercised partial pagination, the scheduler, leases and takeover, inbox replay, a webhook racing a fetch, and capture and failure handling.
- `docker compose --profile test run --rm --no-deps test` passed the full suite of 113 tests.
- `docker compose config --quiet` passed. `RECONCILIATION_ENABLED=true API_PORT=18084 docker compose up --build --wait --wait-timeout 90` started a healthy stack. The Python HTTP smoke run via `docker compose exec -T api python -` returned health `200`, admin `401` without a token, and admin `200` with the token and all four counts at zero.
- `uvx --offline ruff check app alembic tests`, `uvx --offline ruff format --check app alembic tests`, `uv lock --offline --check`, and `git diff --check` passed.

**Handoff.** M4 has no manual gate for starting M5. M5 should verify payment-specific logs, the error contract, and k6 coverage without exposing secrets. Hosted CI, an actual Razorpay test-account reconciliation against provider pagination, and real webhook delivery remain unverified. The scheduler test checked the five-minute interval and triggered one real job execution against the local database. Provider coverage used injected fakes or HTTP mocks.

### Pre-M5 verification started on 12 December 2026

- Resumed from the M1–M4 checkpoints above and the [current codebase map](docs/CODEBASE_MAP.md). No saved graph was present in the shared project folder during this check. The earlier trace and checkpoint results are references for the current review.
- The architecture review traces the documented contract to its implementation. The independent review checks payment invariants, provider assumptions, and failure paths. The engineering review reproduces the local checks and records any fixes and regression results. Record findings and exact checks here before deciding whether M5 can start.

**Evidence from the resumed trace.** Payments Architect used the design corrections in `1b5858a`, the M1–M4 checkpoints, and Ada’s map. The review matched all seven routes and six tables to the contract, migration, and models. The earlier graph was unavailable. A temporary structural graph and source inspection retraced the recovery claim, provider create, and finalization paths for the remaining issues below.

- Payments Engineer reproduced both response orderings of the original `/pay` and recovery rejection race. The changes in `app/services/payments.py`, `app/services/reconciliation.py`, and `tests/test_reconciliation.py` preserve the original receipt while either call can succeed. The two regressions failed before the fix and passed five consecutive runs afterward. An attempt with an unsaved initial response can replay `409 idempotency_request_in_flight` if the original process exits and a recovery retry is rejected. A later successful lookup or retry can resolve it. A saved `202` still replays byte for byte.
- The engineering run on PostgreSQL 15.20 reported 115 passes for `.venv/bin/pytest -q -p no:cacheprovider`, 89 with `tests/test_payments.py tests/test_webhooks.py tests/test_reconciliation.py tests/test_razorpay.py`, and 31 with `tests/test_reconciliation.py` alone. These supersede the 113 full and 29 focused M4 baseline results for the code at that point.
- The same run reported `.venv/bin/alembic upgrade head`, `current`, `check`, `downgrade base`, a second upgrade, and `upgrade head --sql` passing. Downgrade removed the six service tables, re-upgrade restored `0001 (head)`, and `check` found no drift. The loopback smoke via `.venv/bin/python -m uvicorn app.main:app` passed health, byte-identical order replay, pay without provider credentials, order read and cancellation, unsigned webhook rejection, and admin authentication. `docker compose config --quiet`, `uvx --offline ruff check app alembic tests`, `uvx --offline ruff format --check app alembic tests`, `uv lock --offline --check`, and `git diff --check` also passed. These are engineering run results, with separate read-only architecture and reviewer checks.

**Findings from the initial pre-M5 review**

1. **High.** A reconciliation worker can enter a provider create before its lease expires. A replacement worker can then get a rejection and mark the attempt `FAILED` when a cached `202` exists. The first worker’s eventual success can be discarded, leaving a payable provider order while cancellation or a new receipt becomes possible. Source inspection confirms this branch in `app/services/reconciliation.py` (`_leased_order`, `_recover`, `_finish_recovery`). The existing expired-worker test covers a late capture read. Add a PostgreSQL regression for overlapping recovery creates and verify that cancellation and a second attempt stay blocked while the first result is unresolved.
2. **Medium.** The Razorpay order-payments endpoint documents the order ID and describes returning a complete collection. The adapter sends `count` and `skip`, and the shared pager rejects a collection over 100 or a repeated first page. Either response shape can leave a missed capture unresolved. Use the documented order-payments collection and verify a valid capture in a collection of at least 100 items using local fakes. Keep `count` and `skip` for receipt lookup, where Razorpay documents both. [Order-payments reference](https://razorpay.com/docs/api/orders/fetch-payments), [Fetch All Orders reference](https://razorpay.com/docs/api/orders/fetch-all).

**Local corrections.** Recovery now keeps the attempt `UNKNOWN` and its original receipt reserved after any rejected retry. The lease still fences a late write, and a later receipt lookup can link the original order and preserve a cached `202` exactly. The linked-order read now uses the complete order-payments collection. Receipt lookup still paginates separately. The current [codebase map](docs/CODEBASE_MAP.md) describes both corrections.

Payments Engineer reported 116 full PostgreSQL 15.20 tests and 90 focused tests passing. The lease takeover and 101-payment regressions failed before the fixes and passed five consecutive runs afterward. The engineering run also passed Alembic upgrade, downgrade, schema check and SQL rendering, a loopback HTTP smoke, Ruff, Compose configuration, lockfile and whitespace checks. These are engineering results. The independent recheck, hosted CI, and reconciliation and webhook delivery against a real Razorpay test account have separate evidence requirements.

### M5 and M6 acceptance checks

Follow the requested sequence for each milestone. Implement the required work, verify it, address high-priority defects, rerun the affected checks, and record the evidence.

- **M5.** Correlate JSON application logs with a request ID and an order ID when available. Preserve transactional order-state audit rows, public health, and admin-token authentication. A deliberate unhandled error returns a clean `500 internal_error` with the same request ID in the response header, body, and safe server-side trace. Check that credentials, authorization headers, signed request bodies and raw provider error details stay out of logs and error responses.
- **M6.** Use k6 against a local deployed stack with PostgreSQL. Ramp unique order creation to 500 requests per second over 60 seconds and hold for 120 seconds. Measure same-key replay separately with a key per virtual user. Enforce create p95 below 200 ms and an HTTP error rate below 1%. Report p95, p99, achieved requests per second, dropped iterations, and error rate with the raw k6 summary. Record any change needed to meet the target and its measured result.

### M4 through M6 local sign-off on 12 December 2026

- **M4.** Payments Reviewer reran 57 focused checks and all 123 tests on isolated PostgreSQL 18.3 with UTC sessions. The review covered the expired-worker lease, receipt reservation after a rejected retry, exact `202` replay after lookup, and the complete 101-payment collection. See [reconciliation tests](tests/test_reconciliation.py) and [Razorpay adapter tests](tests/test_razorpay.py).
- **M5.** Payments Engineer fixed PostgreSQL error logging after the independent review found signed webhook data in the database logs for failed writes. On the patched Compose stack with PostgreSQL 15.20, the engineer reported 123 test passes, `docker compose config --quiet`, `docker compose up --build --wait --wait-timeout 90`, `docker compose exec -T api alembic check`, Ruff lint and format, and the lockfile check. The isolated test command was `docker compose --profile test run --build --rm test pytest -q -p no:cacheprovider`. Payments Reviewer independently reported 123 passes and confirmed that two signed failure probes rolled back with no payload or signature in the application or database logs. The forced database failure returned a correlated `500 internal_error`. See [Compose database settings](compose.yaml#L5) and [API error handler](app/main.py#L92).
- **M6.** Payments Reviewer checked the saved k6 data. The 120-second hold completed 60,000 creates at 500/s, with 5.886 ms p95, 45.526 ms p99, zero HTTP failures and zero dropped iterations. The separate replay run matched all 3,000 responses byte for byte. Both create thresholds passed on the first measured configuration. See [benchmark results and raw summaries](docs/load_test_results.md#results).

### Deployment checklist

#### M7 local deployment and handoff

- The test-mode demo has a ₹0 out-of-pocket cap. Keep the demo local until a hosting target fits the budget for compute, persistent storage, public networking, and expected traffic.
- The [deployment guide](docs/deploy.md) covers the Linux host, HTTPS hostname, and Razorpay Test Mode setup. GitHub Actions on `main` runs the PostgreSQL suite, checks the deployment with fixtures, and packages the tested SHA with a checksum. The first release uses a manual SSH handoff.
- The [deployment script](deploy/deploy.sh) runs Alembic before starting the API and preserves PostgreSQL and Caddy state across releases. The HTTPS proxy exposes health and the signed webhook. Orders and admin use an SSH tunnel. The base Compose database retains the M5 log settings.
- Payments Engineer reported 123 tests passing, successful workflow lint and archive checks, and a 9.24-second local redeploy. Dusk bot independently ran `docker compose --profile test run --build --rm test pytest -q -p no:cacheprovider` against isolated PostgreSQL 15.20. All 123 tests passed in 2.25 seconds. Alembic reported that the migrated schema matched the models.
- The independent `bash tests/deploy_smoke.sh` passed local HTTPS route isolation, admin access, signed webhook deduplication, safe proxy logs on a failed migration, and byte-identical order replay after redeployment. The local redeploy command took 8.545 seconds. The smoke used a local CA and synthetic provider settings.
- The source is published at [Adithya1217/payments-service](https://github.com/Adithya1217/payments-service). For the Compose deployment, use Razorpay Test Mode, keep credentials in the host's secret configuration, and confirm included GitHub Actions usage before manually packaging a release.

1. Select a hosting target for the Compose deployment and package a reviewed commit with a passing hosted CI run.
2. Provision PostgreSQL, apply the M5 database logging protections, and run `alembic upgrade head` before the API starts serving. Configure the database connection, admin token, Razorpay test keys and webhook secret through the host's secret settings. Enable scheduled reconciliation for the test-mode demo.
3. Use HTTPS for `/health` and the signed Razorpay webhook. Restrict order and admin routes to trusted callers. Public production order access requires caller authorization and merchant-controlled pricing.
4. From the deployed service, verify `/health`, a protected test-order create and replay, actual Razorpay test-mode webhook delivery, and reconciliation of a missed capture. Document the deployment, time a clean redeploy against the 15-minute target, and gate the deploy job on green CI on `main`.

#### Render portfolio demo on 15 December 2026

- The [public demo](https://payments-service-dp3k.onrender.com/) deployed from `cd5f931` on one Free Docker web service in Singapore. The first deploy took 82 seconds. Automatic deploys are off. [Render deploy](https://dashboard.render.com/web/srv-dcge032fngtc73e24q60/deploys/dep-dcge03qfngtc73e24rkg) · [Passing GitHub Actions run](https://github.com/Adithya1217/payments-service/actions/runs/49480167033)
- The live HTTPS check returned `200` with healthy PostgreSQL. The browser showed all four walkthrough steps. Create and replay returned identical `201` responses for one stored order, and a simulated capture moved it to `PAID`. The order, admin, webhook, and OpenAPI routes returned `404`. A write to the demo scenario returned `405`.

### Current status and next steps

- **Phase 0:** complete.
- **Phase 1** is complete after the independent raw-body re-review.
- **Phase 2** is implemented and checked locally against PostgreSQL 15. GitHub Actions is configured and its workflow passed local validation. Its first hosted run is pending.
- **M1** is complete locally. Order creation, read-only status, and durable idempotency passed PostgreSQL checks.
- **M2** is complete locally. The persisted-order payment flow and Razorpay adapter passed PostgreSQL and simulated provider checks.
- **M3** is complete locally. Idempotent cancellation and verified webhook processing passed PostgreSQL tests.
- **M4 through M6** passed independent local review.
- **M7** passed the local Compose rehearsal and the live Render portfolio checks. The hosted Compose deployment still needs its packaged release, protected HTTPS checks, actual Razorpay Test Mode delivery and missed-capture reconciliation, and a timed redeploy.
- **Model selection history:** initial Claude/Gemini assignments needed account setup, and the ChatGPT Plan catalog had no selectable model, so Codex was used temporarily.
- **Current role defaults:** Architect and Reviewer use OpenCode `opencode/deepseek-v4.1-flash-free` at low and high variants, replacing the temporary fallback for those roles. Engineer remains on Codex `gpt-6.2-sol` at high effort.
- **Model setup and limits:** at selection time, OpenCode's Console catalog listed the DeepSeek Flash model at no input/output price for a limited time, and the team catalog listed a 200,000-token context window. This was not a claim of equal quality to the prior verifier model. Provider setup and successful invocation remain unverified, so runtime identity is unknown.
- **Model guardrail:** use only the free Console model path. If setup requires a paid Go plan, leave it and use another no-cost route. Do not use paid endpoints or subscribe to OpenCode Go.
- **Thread behavior:** existing threads keep their prior model; future or newly opened threads use these defaults.
- **Sources:** [OpenCode Console model pricing and free-model terms](https://opencode.ai/docs/console/models/), [OpenCode Go subscription pricing](https://opencode.ai/docs/console/go/).

### Project history

- `e2f2465` strengthened the payment audit findings.
- `b845199` recorded available project team models.
- `4894cf9` drafted the payment service architecture.
- `69e21e4` recorded free DeepSeek model guardrails.
- `1b5858a` corrected the four payment recovery findings.

## Decisions, scope, and limits

- **Rebuild separately.** Reuse only a small Razorpay adapter after validating its behavior. Do not copy the catalog-agent payment boundary or let enriched/LLM-supplied prices authorize charges.
- **Keep the source repository read-only.** Work only in this service repository unless a task explicitly authorizes otherwise.
- **Use deterministic, server-owned payment decisions.** Read the amount from persisted order data and validate client-supplied identifiers and values.
- **Keep Razorpay in test mode.** Keep credentials out of source, logs, commits, and reports. Read secrets from environment variables; keep example values blank.
- **Keep the demo private to a trusted caller.** There is no customer authentication or merchant-price lookup in this design. Production use needs both before it can safely accept payable amounts.
- **Keep provider calls outside database transactions.** Commit a durable local attempt and receipt before calling Razorpay; use short transactions and row locks for local changes.
- **Record the checks that ran.** Record the commands and outcomes for implemented behavior. Record remaining webhook, cancellation, reconciliation, and load tests when they run.
- **No paid model calls, subscriptions, remote pushes, or publishing** are part of this work unless explicitly requested.

## Phase queue

### Phase 0: repository audit

Complete. The `REBUILD` verdict and source-backed findings are in [PROBLEM.md](PROBLEM.md).

### Phase 1: architecture design

The architecture covers the plan's seven required sections, including stack, schema, state machine, dual-write failures, idempotency, endpoint contracts, and reconciliation. The four recovery fixes and the raw-body storage and verification-order correction passed independent review. The Phase 1 gate is clear.

### Phase 2: skeleton and infrastructure

The foundation is implemented. The work log records the local checks and the pending hosted CI run.

## Architecture design


## Scope and trust boundary

The service accepts requests from a trusted demo caller. It stores orders, creates one Razorpay order per local order, and changes local payment state only after a verified webhook or reconciliation check. The service has no product catalog or customer login in this plan, so `POST /orders` accepts an amount from its caller. Do not expose it as a public customer API or use live Razorpay credentials. A production caller needs authenticated merchant-side pricing before this service can safely accept payable amounts.

All money is integer paise. A model or browser never chooses or changes the amount used by Razorpay. The amount is read from the persisted order row. Razorpay network calls happen outside database transactions.

## 1. Stack decisions

| Component | Decision | Why |
|---|---|---|
| Runtime | Python 3.11 | Matches the project plan and provides a stable target for the service. |
| HTTP API | FastAPI | Typed request validation and a small synchronous service surface. |
| Database | PostgreSQL 15 | Durable transactions, JSONB, row locks, and `SKIP LOCKED` support the required concurrency control. |
| ORM/driver | SQLAlchemy 2.0 sync + psycopg2-binary | Synchronous sessions make transaction boundaries easier to inspect and debug. |
| Migrations | Alembic | Every schema change is reviewed and repeatable; no runtime `create_all()`. |
| Local runtime | Docker Compose | Starts the API and Postgres with the same configuration used in CI. |
| Provider | Razorpay test mode | Exercises the real order API without moving real money. Enforce test credentials in configuration and tests. |
| Load checks | k6 | Measures create and replay latency with repeatable scenarios. |
| Tests | pytest + httpx | Tests API contracts and concurrency against real Postgres in Compose. |
| Cache/queue | None; no Redis | Postgres uniqueness, transactions, and a small scheduler cover this demo's needs. |
| Configuration | pydantic-settings | Reads typed settings from environment and `.env`; secrets stay outside source. |
| Logging | structlog JSON output | Emits machine-readable events with request IDs and order IDs. |
| Scheduler | APScheduler BackgroundScheduler | Runs the specified five-minute reconciliation job inside the app process. |

## 2. Database schema

The first four tables preserve the requested schema. `payment_attempts` is an explicit addition: it reserves one provider-order creation per local order while keeping the network call outside a transaction. Its stable receipt makes retries and orphan recovery possible. The `orders` amount check stays positive; the API also rejects amounts below 100 paise because Razorpay's current INR minimum is ₹1.

```sql
CREATE TABLE orders (
    id UUID PRIMARY KEY,                         -- generated by the application
    status TEXT NOT NULL CHECK (status IN (
        'PENDING','AWAITING_PAYMENT','AUTHORIZED','PAID',
        'FAILED','CANCELLED','REFUNDED'
    )),
    amount_paise BIGINT NOT NULL CHECK (amount_paise > 0),
    currency TEXT NOT NULL DEFAULT 'INR' CHECK (currency = 'INR'),
    customer_id TEXT NOT NULL CHECK (length(trim(customer_id)) > 0),
    razorpay_order_id TEXT UNIQUE NULL,
    razorpay_payment_id TEXT UNIQUE NULL, -- winning captured payment; detail rows live in provider_payments
    reconciliation_lease_owner TEXT NULL,
    reconciliation_lease_until TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_orders_status_updated ON orders(status, updated_at);

CREATE TABLE idempotency_keys (
    key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL CHECK (length(request_hash) = 64),
    status TEXT NOT NULL CHECK (status IN ('IN_PROGRESS','COMPLETED','FAILED')),
    response_status INT NULL,
    response_body JSONB NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_idempotency_keys_created ON idempotency_keys(created_at);

CREATE TABLE webhook_events (
    razorpay_event_id TEXT PRIMARY KEY, -- X-Razorpay-Event-Id header
    event_type TEXT NOT NULL,
    raw_body BYTEA NOT NULL, -- exact HTTP request bytes, retained for signature-verified events
    payload JSONB NOT NULL, -- parsed representation derived after signature verification
    processed_at TIMESTAMPTZ NULL
);
CREATE INDEX ix_webhook_events_unprocessed
    ON webhook_events(processed_at) WHERE processed_at IS NULL;

CREATE TABLE state_transitions (
    id BIGSERIAL PRIMARY KEY,
    order_id UUID NOT NULL REFERENCES orders(id),
    from_status TEXT NOT NULL,
    to_status TEXT NOT NULL,
    reason TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_state_transitions_order_created
    ON state_transitions(order_id, created_at);

CREATE TABLE payment_attempts (
    id UUID PRIMARY KEY,
    order_id UUID NOT NULL REFERENCES orders(id),
    idempotency_key TEXT NOT NULL REFERENCES idempotency_keys(key),
    receipt TEXT NOT NULL UNIQUE CHECK (length(receipt) <= 40),
    status TEXT NOT NULL CHECK (status IN (
        'INITIATING','UNKNOWN','LINKED','FAILED','CANCELLED'
    )),
    razorpay_order_id TEXT UNIQUE NULL,
    last_error TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_payment_attempt_active_order
    ON payment_attempts(order_id)
    WHERE status IN ('INITIATING','UNKNOWN','LINKED');
CREATE INDEX ix_payment_attempts_status_updated
    ON payment_attempts(status, updated_at);

-- One row per Razorpay payment entity. A provider order may have multiple
-- payment entities when the customer retries checkout.
CREATE TABLE provider_payments (
    razorpay_payment_id TEXT PRIMARY KEY,
    order_id UUID NOT NULL REFERENCES orders(id),
    status TEXT NOT NULL CHECK (status IN (
        'CREATED','AUTHORIZED','FAILED','CAPTURED','REFUNDED'
    )),
    amount_paise BIGINT NOT NULL CHECK (amount_paise > 0),
    currency TEXT NOT NULL CHECK (currency = 'INR'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_provider_payments_order_status
    ON provider_payments(order_id, status);
```

Postgres generates no UUID extension requirement: the application creates UUIDs. Every application write uses an explicit transaction. `updated_at` is set by the service whenever the row changes. `state_transitions` records actual status changes only; order creation is represented by the order row and its creation timestamp, not a fake `PENDING → PENDING` transition.

The Razorpay receipt is `rcpt_` plus the 32 lowercase hex characters of the payment-attempt UUID, which is 37 characters and unique. Razorpay documents both a unique receipt up to 40 characters and rejection of a second create with the same receipt. Recovery uses the Fetch All Orders endpoint's exact `receipt` filter together with `from`/`to`; it does not invent a fetch-by-receipt endpoint. The query is still fully paginated and its completion rule is defined in §7. Reuse the same receipt for every retry; never mint a new receipt for an unknown attempt. [Create an Order API](https://hdfcbank-collectnow-docs.razorpay.com/api/orders/create/), [Fetch All Orders](https://github.com/razorpay/markdown-docs/blob/master/api/orders/fetch-all.md)

The event identifier is read from Razorpay's `x-razorpay-event-id` request header, not guessed from the JSON body. `raw_body BYTEA` retains the exact request bytes for each accepted event; `payload JSONB` is a separate parsed representation. Never rebuild the signed bytes from JSONB, because JSONB does not preserve the original byte sequence. Razorpay documents the header as the duplicate-event identifier. [Webhook validation and event deduplication](https://hdfcbank-collectnow-docs.razorpay.com/webhooks/validate-test/)

## 3. Order state machine

`transition_order(order, to_status, reason, metadata)` checks this table and inserts the matching `state_transitions` row in the same transaction as the status update. Illegal transitions return `409 Conflict`. Reconciliation may observe the same current state; that is a no-op and creates no transition row.

| From | To | Trigger |
|---|---|---|
| PENDING | AWAITING_PAYMENT | `POST /orders/{id}/pay` has linked a created Razorpay order. |
| PENDING | CANCELLED | `POST /orders/{id}/cancel` from a trusted caller. |
| AWAITING_PAYMENT | PAID | Verified `payment.captured` webhook or reconciliation finding a captured payment with matching provider order ID, amount, and currency. |
| AWAITING_PAYMENT | FAILED | Reserved for a future explicit local expiry policy; disabled in v1 and never caused by one `payment.failed` event. |
| AWAITING_PAYMENT | AWAITING_PAYMENT | Reconciliation confirms no captured payment; no-op with no transition row. |
| PAID | REFUNDED | Full-refund webhook, stretch only. |

`AUTHORIZED` is retained in the requested order enum for a future authorization-only flow; no v1 transition enters it. Razorpay can emit multiple payment entities for an order, and documents that `payment.failed` can be followed by `payment.captured` for the same transaction, including after a UPI retry. Therefore provider payment status is stored per `razorpay_payment_id` in `provider_payments`; a failed event updates that payment row but leaves the order `AWAITING_PAYMENT`. Under the order row lock, a verified capture upgrades that payment row from `FAILED` or `AUTHORIZED` to `CAPTURED` and wins even if earlier events were delivered out of order. The upsert must never downgrade `CAPTURED` to `FAILED` or `AUTHORIZED`, and a `PAID` order never returns to `AWAITING_PAYMENT`. If a distinct payment ID is captured after another payment already paid the order, preserve the first winning order payment ID, keep both payment rows, and emit a manual-review event. The `FAILED` order enum remains reserved because v1 has no agreed expiry policy, and Razorpay payment failure alone does not prove that the order can no longer be paid. Refunds are out of the required milestones; only a full refund may use `PAID → REFUNDED`. [Razorpay payment webhook events](https://github.com/razorpay/markdown-docs/blob/master/webhooks/payments.md), [webhook ordering](https://github.com/razorpay/markdown-docs/blob/master/webhooks/validate-test.md)

## 4. Dual-write failure matrix

| Failure | Local state | Provider state | Recovery |
|---|---|---|---|
| Local order commit succeeds; Razorpay create times out | Order `PENDING`; attempt `UNKNOWN`; idempotency row remains `IN_PROGRESS` with the exact `202` cached | Unknown | Reconciler searches the stored receipt in the bounded provider-order window. Link one exact match; if an exhaustive lookup is empty, retry with the same receipt; if coverage is incomplete or the result is ambiguous, keep `UNKNOWN`. Same-key retries replay the exact cached `202`. |
| Razorpay order created; linking transaction fails | Order and reserved attempt exist; order remains `PENDING`; attempt becomes or remains `UNKNOWN` | Order exists | Reconcile using the receipt and creation window. The startup sweep is stretch; without a unique match, document an orphan and require review. |
| Webhook is lost | `AWAITING_PAYMENT` | Payment may be captured | Five-minute job scans rows older than ten minutes, fetches every page of provider payments for the order, upserts payment-level status, and repairs through `transition_order()` only when a matching capture is found. No capture leaves the order `AWAITING_PAYMENT`. |
| Webhook is duplicated or out of order | One payment row per provider payment ID; order is not failed by a failed attempt | Same event may be repeated; a failed event may precede capture | `webhook_events` primary key on `x-razorpay-event-id` deduplicates event deliveries. Upsert `provider_payments` by payment ID. A captured status cannot be downgraded by a later failed/authorized event. If the first delivery arrived before the provider order was linked, retry that durable inbox event after linkage. |
| Two `/pay` calls use the same key | One idempotency row and one attempt | At most one provider order | Unique idempotency key serializes the request. A duplicate before the first durable response gets an uncached `409`; after a `202` is stored, every retry gets that exact cached `202`, including after reconciliation. |
| Two `/pay` calls use different keys for one order | One active attempt for the order | At most one provider order | `SELECT FOR UPDATE` plus the partial unique index on active `payment_attempts` reserves the order before the network call. The second request returns the linked order if available, otherwise `409`. |
| `/cancel` races `/pay` | One order-lock winner; cancellation cannot proceed while an active attempt exists | No provider order if cancel wins; at most one if pay reserves first | Both paths lock the order first. Cancel returns `409 payment_attempt_unresolved` when an active `INITIATING`, `UNKNOWN`, or `LINKED` attempt exists; if cancel commits first, `/pay` sees `CANCELLED` and does not call Razorpay. |

The second row differs from the original matrix's `no row` outcome: the order and attempt reservation are committed before calling Razorpay. This is required to preserve a stable receipt and recovery reference. Network calls never run inside an open database transaction.

## 5. Idempotency algorithm

The key is required on every mutating client endpoint: `POST /orders`, `POST /orders/{id}/pay`, and `POST /orders/{id}/cancel`. It is globally unique in this demo, so clients must use a fresh random key per logical operation and must not reuse one across endpoints. Hash the HTTP method, normalized path, and canonical JSON body with SHA-256. Reject missing/blank keys with `400`. Reject the same key with a different hash using `422`. The API accepts one printable key of up to 1,024 header bytes after trimming surrounding spaces and tabs.

```text
on request with Idempotency-Key:
  hash = sha256(method + normalized_path + canonical_json(body))
  begin transaction
  for /pay or /cancel, lock the order row before claiming the key
  inserted = INSERT (key, hash, IN_PROGRESS)
             ON CONFLICT (key) DO NOTHING RETURNING key
  if not inserted:
    existing = SELECT * FROM idempotency_keys WHERE key = :key FOR UPDATE
    if existing.request_hash != hash: return 422 key_reused_with_different_body
    if existing.status == COMPLETED:
      return existing.response_status, existing.response_body
    if existing.status == FAILED:
      return existing.response_status, existing.response_body
    if existing.status == IN_PROGRESS:
      if existing.response_status IS NOT NULL and existing.response_body IS NOT NULL:
        return the exact cached response (202 for an unresolved /pay)
      else:
        return 409 request_in_flight (not cached)

  for POST /orders:
    insert the order, save its exact 201 response, mark the key COMPLETED
    commit all three changes together in this transaction

  for POST /orders/{id}/pay or POST /orders/{id}/cancel:
    check the order state under the lock
    for cancel: reject with 409 if an active INITIATING, UNKNOWN, or LINKED attempt exists;
      otherwise transition PENDING → CANCELLED and complete the key in this tx
    for pay: reserve one payment_attempt; commit key and attempt before Razorpay
      call Razorpay outside any database transaction, using the stable receipt
      on definite success: link provider order, transition order, and save the
        exact response and COMPLETED status in a new transaction
      on definite provider rejection: save the error and FAILED status
      on timeout or uncertain outcome: mark attempt UNKNOWN, save the exact
        202 status/body in the key row, and commit before returning 202
      reconciliation resolves the attempt and marks the key COMPLETED or FAILED
        without replacing any response already returned and cached; if no
        response was saved before a crash, save the resolved 201 or 502 response
```

The insert uses `ON CONFLICT DO NOTHING`, avoiding a transaction-aborting uniqueness exception. PostgreSQL's unique-index conflict handling waits for a concurrent claimant to commit or roll back; after a conflict, read the committed row under lock and apply the branches above. For `/orders`, key claim, order insert, and cached response share one transaction, so a crash cannot leave an orphan `IN_PROGRESS` key without an order. For `/pay`, the durable attempt and receipt let reconciliation recover a crash after the claim commit. A duplicate arriving before the original request has committed its first response may receive an uncached `409`. Once the unknown outcome is durably returned as `202`, `response_status` and `response_body` are immutable for that key: same-key retries replay the exact `202`, even after reconciliation completes. The response includes `status_url: /orders/{id}`; the GET resource reports the current order and latest payment-attempt state. Reconciliation updates the idempotency operation status but never rewrites the cached `202` into a later `201`. If reconciliation finishes before any response was cached (for example, the process crashed after the claim commit), it atomically saves the resolved `201` or `502` and the final key status; if a `202` was already cached, it atomically updates the final key status while preserving that exact response.

## 6. Endpoint contracts

Normal error responses use JSON with a stable `error` code. A `409 illegal_transition` response also includes `from` and `to`; a `500 internal_error` follows the M5 contract and includes `request_id`. Validation errors must not echo secrets or raw provider responses.

| Method and path | Required headers | Request body | Success response | Errors |
|---|---|---|---|---|
| `POST /orders` | `Idempotency-Key` | `{ "amount_paise": int, "currency": "INR", "customer_id": str }` | `201` with `{id, status: "PENDING", amount_paise, currency, customer_id, created_at}`. Exact cached body on replay. | `400 missing_idempotency_key` or `invalid_idempotency_key`, `422 validation_error` or `idempotency_key_reused_with_different_body`, `409 idempotency_request_in_flight`. |
| `GET /orders/{id}` | None | None | `200` with the create response fields at their current values, `updated_at`, and `latest_payment_attempt: {id, status, razorpay_order_id}` when present. This is the status resource for a cached `202`. | `404 order_not_found`. |
| `POST /orders/{id}/cancel` | `Idempotency-Key` | Empty body. | `200` with `{id, status: "CANCELLED"}` after `PENDING → CANCELLED`; replay is cached. | `400 missing_idempotency_key` or `invalid_idempotency_key`; `404 order_not_found`; `409 illegal_transition`, `payment_attempt_unresolved`, or `idempotency_request_in_flight`; `422 validation_error` or `idempotency_key_reused_with_different_body`. |
| `POST /orders/{id}/pay` | `Idempotency-Key` | Empty body. Amount and currency come only from the stored order. | `201` with `{id, status: "AWAITING_PAYMENT", razorpay_order_id}` after provider order linkage or when the order is already linked and awaiting payment. Replay is cached. | `400 missing_idempotency_key` or `invalid_idempotency_key`; `404 order_not_found`; `409 illegal_transition`, `payment_attempt_in_flight`, or `idempotency_request_in_flight`; `422 validation_error` for any nonempty body or `idempotency_key_reused_with_different_body`; `502 provider_order_rejected`; `503 provider_unavailable` for a new operation without a configured provider; `202 {id, payment_attempt_id, status: "provider_outcome_unknown", status_url: "/orders/{id}"}` while reconciliation is pending. Persist that exact 202 response before sending it. |
| `POST /webhooks/razorpay` | `X-Razorpay-Signature`, `x-razorpay-event-id` | Raw JSON bytes. | `200 {"status":"processed"}`, `200 {"status":"duplicate"}`, `200 {"status":"pending_link"}` when saved for retry until local linkage, or `200 {"status":"ignored"}` for unsupported/out-of-state events. | `400 invalid_signature`, `malformed_event`, or `missing_event_id`. |
| `GET /health` | None | None | `200 {"status":"ok","db":"ok"}` after `SELECT 1`. | `503 {"status":"error","db":"error"}` when Postgres is unavailable. |

The webhook handler reads up to 1 MiB of raw bytes and requires one signature and one printable ASCII event ID of up to 255 bytes. It verifies HMAC-SHA256 over the exact request bytes before decoding or parsing JSON. The endpoint rejects signatures when `RAZORPAY_WEBHOOK_SECRET` is blank. After verification, the handler persists the original bytes in `webhook_events.raw_body` and the parsed JSON separately in `webhook_events.payload`. Use the Razorpay test-mode webhook secret when configuring test delivery.

`POST /orders` validates `amount_paise` is an integer, positive, and at least ₹1.00 in paise, currency is INR, and customer_id is non-empty. `/pay` and `/cancel` both lock the order row before checking or changing payment-attempt state. Cancel checks for an active `INITIATING`, `UNKNOWN`, or `LINKED` attempt under the order lock and returns `409 payment_attempt_unresolved` before checking the order transition; this serializes cancellation with provider-order creation. If the create outcome remains unknown, cancellation stays blocked until receipt recovery resolves it. This API has no customer authentication by design in the demo; keep it behind a trusted caller or local test setup. The full payment object is never returned to an LLM or caller.

`POST /admin/reconcile` requires one valid `X-Admin-Token` and returns `200 {scanned, repaired, skipped, unresolved}` or `401 invalid_admin_token`. `/health` stays unauthenticated.

## 7. Reconciliation job

APScheduler starts `reconcile_stale_awaiting_payment_orders` every five minutes, guarded by `RECONCILIATION_ENABLED=true`. It also retries verified webhook inbox rows whose `processed_at IS NULL` and whose referenced provider order has since been linked, and sweeps stale `INITIATING`/`UNKNOWN` payment attempts for orphan Razorpay orders. The normal payment repair query is:

```sql
SELECT id FROM orders
WHERE status = 'AWAITING_PAYMENT'
  AND updated_at < now() - interval '10 minutes'
  AND (reconciliation_lease_until IS NULL OR reconciliation_lease_until < now())
FOR UPDATE SKIP LOCKED;
```

Inside a short transaction, claim each selected order by setting `reconciliation_lease_owner` and `reconciliation_lease_until`, then commit. Outside the transaction, fetch the provider order and its complete payment collection using `GET /v1/orders/{id}/payments`. Validate the collection, reject duplicate payment IDs, and verify provider order ID, payment order ID, amount, currency, and captured status against the local order. Upsert each observed payment by its Razorpay payment ID in `provider_payments`; a failed payment updates only its payment row. A verified webhook must perform the same amount, currency, and provider-order checks before changing payment or order state. Webhook processing locks the order before the payment row and uses the same no-downgrade upsert rule. A capture transitions `AWAITING_PAYMENT → PAID` even if a failed event for that payment was processed first. If no capture is found, keep the order `AWAITING_PAYMENT`. In a second transaction, lock the order, confirm the lease owner, apply `transition_order()` when needed, write the state transition, update the idempotency operation status, and clear the lease. Do not change a cached response when the operation status changes. `FOR UPDATE SKIP LOCKED` prevents two workers from claiming the same row; the lease prevents holding a database lock over the network call.

For an unknown order-create result, take one fixed UTC `scan_started_at` per lookup. Query Fetch All Orders with the exact `receipt`, `from = floor(payment_attempt.created_at - 300 seconds)`, `to = ceil(scan_started_at + 300 seconds)`, `count=100`, and `skip=0`. Keep the same `from` and `to` for every page; increment `skip` by the number of returned items and continue until a successful page returns fewer than 100 items (including an empty page). The ±300-second margin is a local clock-skew allowance, not a Razorpay guarantee; receipt uniqueness is the duplicate-prevention guarantee. Accept only exact receipt matches whose amount and currency match the local order. A unique match links the provider order and changes `PENDING → AWAITING_PAYMENT`. A successful exhaustive empty scan permits retrying the provider create with the same receipt; if Razorpay rejects it as a duplicate, repeat the lookup with backoff. Never rotate the receipt. Any failed page, rate limit, malformed response, or pagination limit hit means coverage is incomplete: keep the attempt `UNKNOWN`, leave the idempotency operation unresolved, and retry the lookup later. Do not call an incomplete search “absence.” For a valid webhook that arrives before local linkage, persist it with `processed_at IS NULL`, acknowledge it with `200`, and retry it from the inbox after the order link is recovered. A processed event ID must never be applied twice.

A rejected recovery create settles only that call. Keep the attempt `UNKNOWN` and its receipt reserved because an older call may still succeed, including a call started under an expired lease. Retry lookup after the normal backoff. Preserve a cached `202` byte for byte. With no cached response, the same key returns `409 idempotency_request_in_flight` until recovery resolves the request.

Every repair logs one JSON INFO event with `request_id`, `order_id`, `from`, `to`, `provider_status`, and `event=reconciliation_repair`. A failed payment attempt alone never transitions an order to `FAILED`; v1 keeps it `AWAITING_PAYMENT` until capture, cancellation where allowed, or a future explicitly designed expiry policy. `POST /admin/reconcile` runs the same function on demand and returns counts of scanned, repaired, skipped, and unresolved rows.

## Transaction boundaries and tests

Every local order status change and its `state_transitions` row commit together. Razorpay calls occur between transactions. Phase 2 ran `test_health` against PostgreSQL. M1 tests create/replay/mismatch cases plus 100 same-key concurrent requests against real Postgres. M2 verified exact `202` replay after simulating a later state update. M3 checks failed and captured events in both delivery orders, the pay/cancel race in both directions, and cancellation with a linked attempt. M4 must include `test_unknown_pay_replays_exact_cached_202_after_reconciliation` and `test_receipt_search_paginates_and_incomplete_coverage_stays_unknown`. Later milestones add payment-specific logs, error contracts, and k6 coverage. Record benchmarks only after they run.

## Provider references

- [Razorpay Create Order API](https://hdfcbank-collectnow-docs.razorpay.com/api/orders/create/): amount uses currency subunits; receipt is unique with a 40-character limit; duplicate receipt creation is rejected.
- [Razorpay Fetch All Orders](https://github.com/razorpay/markdown-docs/blob/master/api/orders/fetch-all.md): supports receipt filtering plus `from`, `to`, `count`, and `skip`; `count` is capped at 100.
- [Razorpay payment webhook events](https://github.com/razorpay/markdown-docs/blob/master/webhooks/payments.md): a `payment.failed` webhook can be followed by `payment.captured` for the same transaction, including UPI retries.
- [Razorpay webhook ordering](https://github.com/razorpay/markdown-docs/blob/master/webhooks/validate-test.md): event delivery order is not guaranteed.
- [Razorpay Webhook validation](https://hdfcbank-collectnow-docs.razorpay.com/webhooks/validate-test/): verify HMAC-SHA256 on the raw body using the webhook secret; deduplicate with the `x-razorpay-event-id` header.
- [Razorpay Orders APIs](https://hdfcbank-collectnow-docs.razorpay.com/api/orders/): an order's associated payments can be retrieved for status checks.

## Project rules for future work

These are the active repository rules, retained here because the project now keeps its working notes in two Markdown files:

- Read both project documents before taking work; use this solution log for status and decisions, and [PROBLEM.md](PROBLEM.md) for the source-backed audit.
- Treat `../catalog-agent` as read-only unless a task explicitly says otherwise. Work only in this service repository.
- Payment authorization must be deterministic and server-owned. An LLM may interpret a request or explain a decision, but cannot choose the final amount, authorize a charge, or bypass state rules. Derive payable amounts from persisted server data and validate client inputs.
- Keep credentials out of source, logs, commits, and reports. Use environment variables and blank `.env.example` values. Use Razorpay test mode only.
- Do not send messages, publish, push a remote branch, or make paid calls unless explicitly asked. Do not use paid model endpoints or subscribe to OpenCode Go for this project.
- Each phase stays open until its acceptance criteria are met. Report what was inspected or run with file/section evidence, and do not claim a check passed unless it ran.
