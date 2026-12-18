# Public release hardening

Reviewed from `55d3ef3` on 15 December 2026. The PostgreSQL tests and demo smoke passed. The 18 December update documents the measured Compose result and uses the 12 December native run as the reference for the k6 design thresholds.

## Changes and acceptance evidence

| Step | Change | Acceptance evidence |
| --- | --- | --- |
| 0 | Recorded the seven baseline audit findings. | [Audit commands and results](AUDIT_FINDINGS.md#acceptance-evidence) |
| 2 | Rewrote the first screen with the scoped invariant, concurrency result, benchmark status, live link, and Docs index. | The README renderer found six sections and resolved all 33 repository links. The headline links the three test files covering orders, payment attempts, and webhooks. [README](../README.md#L1) |
| 3 | Explained the startup scenario and showed how to exercise the real API with Compose. | The demo smoke passed asset, replay, capture, and public route checks. [Walkthrough](../README.md#what-the-live-demo-is-and-isnt) · [Smoke assertions](../tests/demo_smoke.sh#L43) |
| 4 | Added deployment options, with local Compose as the starting point for the API. | The Markdown renderer produced one table with three deployment rows. The original demo and Render instructions match `55d3ef3` byte for byte. [Options](../README.md#deployment-options) |
| 5 | Repeated the 100-request PostgreSQL test and ran both k6 scenarios locally. Recorded the dated commands, outputs, and measurements and linked the README to them. | The focused test passed in 0.19 s. The create run exited `99` with 291.682 ms hold p95, 59,619 requests at 496.825 requests/s, zero HTTP failures, and 382 dropped iterations across ramp and hold. All 3,000 measured replays passed. [Dated results and raw exports](load_test_results.md#compose-rerun-on-15-december-2026) |
| 6 | Verified builds and tests using the Python bases already committed in `cd5f931`. | The `linux/arm64` API and test builds and `linux/amd64` demo build succeeded. The PostgreSQL suite and demo smoke passed. Docker Scout was available during the build checks. No vulnerability scan ran. [Git history and base tags](AUDIT_FINDINGS.md#base-declaration-history) |
| 8 | Added known limitations for the read-only demo, provider-side double captures, and concurrency evidence. | The rendered README contains all three limitations, each with repository proof links. [Known limitations](../README.md#known-limitations) |
| 10 | Repeated the final Compose and demo checks, rendered the README, checked its links, and recorded the proof map below. | [Final acceptance output](#final-acceptance-output) |
| Release gate | Updated the benchmark headline, known limitations, k6 threshold comments, and release checklist. | The README links to both measured runs. The native run exited `0`. The informational Compose run exited `99`. [Release gate](RELEASE_CHECKLIST.md#e-release-gate) · [k6 thresholds](../k6/load_test.js#L49) |

## Skipped steps

Steps 1, 7, and 9 were skipped as approved. `AGENTS.md` already contained contributor guidance, the audit flagged no unused dependencies, and `cd5f931` already updated the base images. Step 6 was treated as build and test verification of those images. Step 10 was treated as the final verification and change summary requested in the approval.

## README proof map

| README claim or instruction | Repository evidence |
| --- | --- |
| Same-key retries create one order and return identical responses. Zero duplicate orders across 100 concurrent same-key requests. | [100-request test](../tests/test_orders.py#L234), [order transaction](../app/services/orders.py#L31), and [fresh PostgreSQL test output](load_test_results.md#commands-and-exit-status). The test asserts one order, one completed idempotency record, and 100 byte-identical `201` responses. |
| At most one active payment attempt per order during retries. | [Payment race](../tests/test_payments.py#L295) verifies one call to a fake provider and one stored attempt. [The payment service](../app/services/payments.py#L27) defines and checks the active statuses. |
| Duplicate webhook deliveries are deduplicated. Distinct captures are recorded, with the first retained on the order and the second flagged for manual review. | [Duplicate-delivery test](../tests/test_webhooks.py#L141), [second-capture test](../tests/test_webhooks.py#L212), and [order state machine](../SOLUTION.md#3-order-state-machine). |
| The Apple Silicon Compose hold measured 642 ms p95 at a 500 requests/s target and dropped 11,684 of 74,999 iterations across the run. The native hold measured 5.88 ms p95 at 500 requests/s with zero drops. | [18 December Compose setup](load_test_results.md#clean-compose-rerun-on-18-december-2026) · [Raw Compose output](load_test_results.md#raw-k6-create-output) · [12 December native results](load_test_results.md#results) |
| The 100-request test runs in-process against one FastAPI app and PostgreSQL. Multi-worker and real-network concurrency remain unverified. | [ASGI client fixture](../tests/conftest.py#L19), [concurrency test](../tests/test_orders.py#L234), and [audit scope](AUDIT_FINDINGS.md#findings). |
| Live demo URL and Free instance with a wake-up delay. | [Hosted deployment and checks](../SOLUTION.md#render-portfolio-demo-on-15-december-2026) record the URL and Free plan. The README's [Render settings](../README.md#deploy-to-render) link to Render's published wake-up guidance. |
| Fixed scenario creates and replays one order, links a simulated provider order, and records a simulated capture to `PAID`. | [Scenario and startup](../app/demo/server.py#L40), [demo smoke assertions](../tests/demo_smoke.sh#L43), and [hosted snapshot](AUDIT_FINDINGS.md#hosted-walkthrough). |
| The demo's Replay button displays a saved response, and the public app has no POST, admin, or webhook route. | [Browser controls](../app/demo/demo.js#L25), [public demo guide](deploy.md#public-portfolio-demo-on-render), and [route checks](../tests/demo_smoke.sh#L69). |
| Full local Compose serves the real API on `127.0.0.1:8000` by default, runs migrations first, and supports Razorpay Test Mode. | [Environment template](../.env.example), [Compose services and port binding](../compose.yaml#L32), [API entry point](../Dockerfile#L24), and [Test Mode setup](deploy.md#before-launching). |
| Production-style Linux deployment combines the base Compose file and an overlay that adds Caddy HTTPS and schedules reconciliation. | [Deploy script](../deploy/deploy.sh#L12), [Compose overlay](../compose.deploy.yaml#L8), and [deployment guide](deploy.md#compose-deployment-with-razorpay-test-mode). |
| The original local demo uses disposable PostgreSQL 15 over a Unix socket, accepts `PORT`, and needs no external credentials. The Render settings use the demo Dockerfile, `/health`, and empty environment and disks. | [Demo Dockerfile](../Dockerfile.demo), [startup script](../deploy/start-demo.sh), [local smoke test](../tests/demo_smoke.sh), and [hosted setup](deploy.md#public-portfolio-demo-on-render). |
| The Docs index leads to the architecture, the dual-write failure matrix, and recorded performance evidence. | [Architecture](../SOLUTION.md#architecture-design), [failure matrix](../SOLUTION.md#4-dual-write-failure-matrix), and [local benchmark](load_test_results.md#clean-compose-rerun-on-18-december-2026). |

## Final acceptance output

The Compose run used disposable local database settings. PostgreSQL reported `15.20 (Debian 15.20-1.pgdg13+1)`. The API/migration and test images built for `linux/arm64`.

```sh
docker compose --env-file /dev/null -f compose.yaml -p payments-step10-9038f2e5 --profile test run --build --rm -T test
```

```text
123 passed in 1.91s
pytest_exit=0 end_utc=2026-12-15T07:20:45Z
cleanup_exit=0
```

```sh
DOCKER_DEFAULT_PLATFORM=linux/amd64 bash tests/demo_smoke.sh
```

```text
Demo smoke passed: explicit PORT, healthy PostgreSQL, assets, replay, capture, and public route isolation.
PostgreSQL socket check passed: TCP disabled, migration at 0001, one order, one captured payment.
Demo container shut down within 10 seconds.
demo_smoke_exit=0 end_utc=2026-12-15T07:20:43Z
```

The Markdown check used `uv run --no-project --with markdown-it-py python` with table rendering enabled. It parsed the rendered README, checked the required headline and sections, resolved repository file and anchor links, and compared the original instructions to the baseline.

```text
README rendered: 6 sections, 3 deployment rows, 33 valid repository links
Change summary rendered: 2 tables, 44 valid repository links
Existing local demo and Render instructions match the baseline.
Contributor guide, build declarations, dependencies, tests, and k6 script match the baseline.
```

`git diff --check` exited `0` on 15 December. On 18 December only C1, C2, and E1 were rechecked against the README, the saved benchmark evidence, and the k6 configuration. [Release checklist](RELEASE_CHECKLIST.md#c-readme-claims)
