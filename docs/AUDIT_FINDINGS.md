# Step 0 release audit

Baseline `main` at `55d3ef3`, 15 December 2026.

## Findings

1. **README headline numbers are absent.** The README has the Render link and wake-up note, plus local demo instructions. It gives neither the 100-request concurrency result nor the k6 p95 and throughput. [README](../README.md)
2. **The contributor instructions are clean.** They cover project scope, deterministic payment authorization, Razorpay Test Mode, and evidence for checks. No persona, orchestration, model, or team-roleplay text appears. The condition for Step 1's rewrite is unmet. [Project instructions](../AGENTS.md)
3. **Render serves a fixed, read-only walkthrough with clickable views.** At boot it runs order creation, same-key replay, provider linking, and simulated capture against PostgreSQL. The browser fetches the recorded result once and switches among its four views. The deployed app exposes no public order POST, admin route, or Razorpay webhook route. [Demo startup](../app/demo/server.py#L115) · [Browser code](../app/demo/demo.js#L25) · [Deploy guide](deploy.md#public-portfolio-demo-on-render)
4. **The deployment files serve distinct purposes.** The README points to two entry points without a side-by-side explanation. The overlap in filenames can obscure how the Compose files fit together. [README](../README.md) · [Deploy guide](deploy.md)

   | File | Purpose |
   | --- | --- |
   | [Dockerfile](../Dockerfile) | Full API runtime and pytest build targets |
   | [Dockerfile.demo](../Dockerfile.demo) | Standalone Render walkthrough with disposable PostgreSQL 15 |
   | [compose.yaml](../compose.yaml) | Base stack for PostgreSQL, migrations, the full API, and the test profile |
   | [compose.deploy.yaml](../compose.deploy.yaml) | Overlay for the Linux-host workflow. Adds restart and logging settings, Razorpay Test Mode configuration, reconciliation, and Caddy HTTPS. [Deploy script](../deploy/deploy.sh#L14) |

5. **README has no Docs index.** It links to the deployment guide and work log in prose. The existing documents already contain the requested destinations. [README](../README.md) · [Architecture](../SOLUTION.md#architecture-design) · [Dual-write failure matrix](../SOLUTION.md#4-dual-write-failure-matrix) · [Load-test results](load_test_results.md#results)
6. **Both Python base tags float.** Git records all four `FROM` lines at commit `cd5f931`, 15 December 2026 at 12:02:39 India time. Docker Hub timestamps describe its current tags and leave past build digests unverified.

   | Declaration | Last changed in this repo | Docker Hub tag update (UTC) |
   | --- | --- | --- |
   | [Dockerfile line 1](../Dockerfile#L1) · `python:3.11-slim AS base` | `cd5f931` | [28 November 2026 at 05:06:36](https://hub.docker.com/v2/namespaces/library/repositories/python/tags/3.11-slim) |
   | [Dockerfile line 11](../Dockerfile#L11) · `base AS test` | `cd5f931` | Inherits `base` |
   | [Dockerfile line 18](../Dockerfile#L18) · `base AS runtime` | `cd5f931` | Inherits `base` |
   | [Dockerfile.demo line 1](../Dockerfile.demo#L1) · `python:3.11-slim-bookworm` | `cd5f931` | [24 November 2026 at 14:07:09](https://hub.docker.com/v2/namespaces/library/repositories/python/tags/3.11-slim-bookworm) |

7. **The existing concurrency and idempotency tests passed.** The 100-request test sends identical bodies and the same key. It asserts 100 byte-identical `201` responses, exactly one stored order for the test customer, and one completed idempotency record in PostgreSQL. The requests enter a single FastAPI instance in-process via HTTPX, with separate request transactions against PostgreSQL. A companion test verifies replay through a fresh app instance, and the rollback test verifies atomic order and key persistence. Concurrent requests across multiple network workers remain unverified. [100-request test](../tests/test_orders.py#L234) · [HTTPX fixture](../tests/conftest.py#L19) · [Fresh-app replay](../tests/test_orders.py#L59) · [Rollback test](../tests/test_orders.py#L196)

## What the evidence supports

- **0 duplicate local orders across 100 concurrent same-key requests** is supported by the PostgreSQL test. The payment race used a fake provider and recorded one provider create call and one attempt. With 20 deliveries of a fixture-signed webhook, one was processed, 19 were acknowledged as duplicates, and one `PAID` transition persisted. A different test explicitly records both distinct captures, keeps the first on the order, and flags the second for manual review. Reconciliation tests exercise recovery from a missing capture and replay after reconciliation. The requested “Charges a customer exactly once” headline would overstate the evidence for real provider charges. [Order test](../tests/test_orders.py#L234) · [Payment race](../tests/test_payments.py#L295) · [Duplicate webhook](../tests/test_webhooks.py#L141) · [Second capture](../tests/test_webhooks.py#L212) · [Recovery tests](../tests/test_reconciliation.py#L497)
- **p95 under 6 ms at 500 requests/s** is supported for the saved 12 December **local** create hold. The raw p95 is 5.886 ms, across 60,000 requests over 120 seconds, with zero HTTP failures and zero dropped iterations. The run used a single local Uvicorn worker and disposable PostgreSQL, with provider settings blank. The script requires a loopback URL and posts to the full API's `/orders` route. A fresh run is **PENDING VERIFICATION**. TODO for Step 5 after approval: rerun locally and record the dated raw output. [Environment and results](load_test_results.md) · [Raw k6 export](load-test/2026-12-12/create-summary.json#L114) · [k6 script](../k6/load_test.js#L7)
- **Baseline CI passed.** The `foundation` job and its PostgreSQL test step succeeded on this commit. The manual `prepare-deploy` job was skipped on the push. The workflow defines no k6 or Render demo smoke step. [GitHub Actions run](https://github.com/Adithya1217/payments-service/actions/runs/49481149692) · [CI definition](../.github/workflows/ci.yml#L24)

## Acceptance evidence

### Focused PostgreSQL tests

Payments Engineer ran the following command in an isolated Compose project using temporary local database settings and blank provider configuration.

```sh
docker compose --env-file /dev/null -f compose.yaml -p payments-step0-66510 \
  --profile test run --build --rm -T test pytest -v -p no:cacheprovider \
  tests/test_orders.py::test_100_concurrent_requests_create_one_order \
  tests/test_orders.py::test_create_get_and_replay_after_order_changes \
  tests/test_orders.py::test_failed_cache_write_rolls_back_order_and_key \
  tests/test_payments.py::test_concurrent_same_and_different_keys_make_one_provider_call \
  tests/test_webhooks.py::test_webhook_authenticates_exact_bytes_and_deduplicates_concurrently \
  tests/test_webhooks.py::test_second_capture_keeps_first_payment_and_logs_manual_review \
  tests/test_reconciliation.py::test_unknown_pay_replays_exact_cached_202_after_reconciliation \
  tests/test_reconciliation.py::test_large_payment_collection_repairs_missing_capture_and_preserves_capture_wins
```

```text
project=payments-step0-66510 start_utc=2026-12-15T06:54:44Z
============================== 8 passed in 0.52s ===============================
pytest_compose_exit=0 end_utc=2026-12-15T06:54:52Z
15.20 (Debian 15.20-1.pgdg13+1)
cleanup_exit=0 utc=2026-12-15T06:54:53Z
```

### Saved load-test export

```sh
jq -c '.metrics | {
  requests:."http_reqs{scenario:create_hold}".count,
  p95_ms:."http_req_duration{scenario:create_hold}"."p(95)",
  http_failure_rate:."http_req_failed{scenario:create_hold}".value,
  dropped:.dropped_iterations.count
}' docs/load-test/2026-12-12/create-summary.json
```

```json
{"requests":60000,"p95_ms":5.886,"http_failure_rate":0,"dropped":0}
```

### Hosted walkthrough

Payments Architect exercised all four views and made this read-only request. The fields show two `201` responses, byte equality, one stored order, and its recorded status before and after the simulated capture.

```sh
curl -fsS --max-time 25 https://payments-service-dp3k.onrender.com/demo/scenario |
  jq -c '[.create.status_code,.replay.status_code,.replay.byte_identical,.replay.persisted_orders,.link.response.status,.capture.order_status]'
```

```json
[201,201,true,1,"AWAITING_PAYMENT","PAID"]
```

### Base declaration history

```sh
git grep -n -i -E '^FROM[[:space:]]+' 55d3ef3 -- Dockerfile Dockerfile.demo
for line in 1 11 18; do
  git blame --date=iso-strict -L "$line,$line" 55d3ef3 -- Dockerfile
done
git blame --date=iso-strict -L 1,1 55d3ef3 -- Dockerfile.demo
```

```text
cd5f931d 2026-12-15T12:02:39+05:30 Dockerfile:1 FROM python:3.11-slim AS base
cd5f931d 2026-12-15T12:02:39+05:30 Dockerfile:11 FROM base AS test
cd5f931d 2026-12-15T12:02:39+05:30 Dockerfile:18 FROM base AS runtime
cd5f931d 2026-12-15T12:02:39+05:30 Dockerfile.demo:1 FROM python:3.11-slim-bookworm
```

The output above combines the grep paths and Git blame timestamps for readability.

## Approval checkpoint

This audit covers Step 0. Steps 1–7 await approval. The fresh load run, release test suite, and image rebuilds belong to those later steps.
