# Release checklist · 18 December 2026

The runtime checks used local `main` at `b270eaa`. GitHub's public `main` was at `55d3ef3` when checked with `git ls-remote`. The four commits between them changed only README and docs. The live demo was checked at the URL in the README. The license and release docs are local commits.

## A. Deployment

| Check | Result | Evidence |
| --- | --- | --- |
| A1. Live health | PASS | Attempt 1 exited 28 after 30,006 ms with no body. Attempt 2 exited 0 and returned healthy PostgreSQL. Both results are below. |
| A2. Live scenario | PASS | Attempt 1 also exited 28. The retry returned create `201`, replay `201`, `byte_identical=true`, `persisted_orders=1`, and capture `order_status=PAID`. The returned create and replay response objects matched, and the captured order ID matched the created ID. |
| A3. Wake disclaimer | PASS | [README:7](../README.md#L7) says about a minute after inactivity. [Render's spin-down policy](https://render.com/docs/free.md#spinning-down-on-idle) documents the estimate. |
| A4. Demo route isolation | PASS | The route scan found zero mutating methods or dynamic route registrations in the [demo app](../app/demo/server.py#L115) and [included health router](../app/routers/health.py#L11). The app registers GET on `/`, `/health`, `/demo/scenario`, and two assets. The startup lifespan runs the writes and GET returns the saved snapshot. The local smoke check exercised write-route rejection. |
| A5. Local Compose health | PASS | `docker compose up -d`, then `curl -fsS --max-time 4 http://localhost:8000/health`. Two startup probes got an empty reply, then PostgreSQL reported healthy. The [template](../.env.example#L1) and [Compose file](../compose.yaml#L1) require `DATABASE_URL` pointed at the Compose `db` service and a matching `POSTGRES_PASSWORD`. An isolated Compose project used disposable database credentials and blank provider settings. |
| A6. Demo smoke | PASS | `bash tests/demo_smoke.sh` exited 0. Exact tail below. |
| A7. Full pytest suite | PASS | `docker compose --profile test run --build --rm -T test` exited 0 against PostgreSQL. Summary below. |

Both live GETs used `curl -fsS --max-time 30` with the README base URL. The retry began at `2026-12-18T07:37:27Z`. The interval between attempts was unmeasured, so the requested 60-second pause is **UNVERIFIED**.

```text
/health attempt 1
curl: (28) Operation timed out after 30006 milliseconds with 0 bytes received
/health attempt 2
{"status":"ok","db":"ok"}
/demo/scenario attempt 1
curl: (28) Operation timed out after 30006 milliseconds with 0 bytes received
```

Raw `/demo/scenario` response on attempt 2

```json
{"scenario":"simulated_capture","create":{"status_code":201,"response":{"amount_paise":24900,"created_at":"2026-12-18T07:36:59.046682+00:00","currency":"INR","customer_id":"portfolio-demo","id":"a70eea40-02f0-48af-9e22-3370f1b0d77e","status":"PENDING"}},"replay":{"status_code":201,"response":{"amount_paise":24900,"created_at":"2026-12-18T07:36:59.046682+00:00","currency":"INR","customer_id":"portfolio-demo","id":"a70eea40-02f0-48af-9e22-3370f1b0d77e","status":"PENDING"},"byte_identical":true,"persisted_orders":1},"link":{"status_code":201,"response":{"id":"a70eea40-02f0-48af-9e22-3370f1b0d77e","status":"AWAITING_PAYMENT","razorpay_order_id":"order_PortfolioDemo"}},"capture":{"event":"payment.captured","event_status":"processed","payment_status":"CAPTURED","order_status":"PAID","order_id":"a70eea40-02f0-48af-9e22-3370f1b0d77e"}}
```

Local `/health` after startup

```json
{"status":"ok","db":"ok"}
```

Demo smoke tail and pytest summary

```text
Demo smoke passed: explicit PORT, healthy PostgreSQL, assets, replay, capture, and public route isolation.
PostgreSQL socket check passed: TCP disabled, migration at 0001, one order, one captured payment.
Demo container shut down within 10 seconds.
123 passed in 3.39s
```

## B. GitHub hygiene

| Check | Result | Evidence |
| --- | --- | --- |
| B1. Agent and prompt filenames | PASS | The filename scan hit only [AGENTS.md](../AGENTS.md#L1) on both refs. Its contents are contributor guidance for the repository, with no personas, model names, or delegation. The project work log does have old model and team setup notes outside the prescribed filename scan. [SOLUTION.md:226](../SOLUTION.md#L226) |
| B2. Credential filenames and template | PASS | The credential filename scan had no hits on either ref. `git ls-files -- .env .env.example` returned only `.env.example`. Database, payment provider and admin entries are empty. The scheduler defaults to `false`. [.env.example:1](../.env.example#L1) |
| B3. Former infrastructure identifiers | PASS | The requested `git grep -n -iE` returned no hits on local or public `main`. A pickaxe search of public `main` also returned no commits matching the requested identifiers. |
| B4. Generated prose | PASS | The requested terms and both heading phrases had no hits in README or docs on either audited ref. |
| B5. Commit history | PASS | `git rev-list --count b270eaa` returned 12 before release edits. `git log --oneline -30 b270eaa` shows distinct service, deploy, and evidence commits. Last eight below. |
| B6. Worktree and ignores | PASS | `git status --porcelain` was empty before edits. `git check-ignore -v .env .venv/probe app/__pycache__/probe probe.db` matched [.gitignore:1](../.gitignore#L1), lines 1, 2, 3, and 5 respectively. |
| B7. License | PASS | Public repo metadata showed `visibility=public` and `license=null`. Added [MIT LICENSE](../LICENSE#L1) locally in `263a57c`. The public ref checked during this audit predates it. [Repository metadata](https://api.github.com/repos/Adithya1217/payments-service) |

Exact B1 and B2 filename expressions

```sh
git ls-files | grep -iE 'agents?\.md|claude\.md|\.cursorrules|prompt|team\.md|orchestrat'
git ls-files | grep -iE '\.env$|secret|credential|\.pem$|\.key$'
```

Equivalent B3 and B4 expressions for rerunning against the tracked tree

```sh
git grep -n -iE 'rds[.]amazonaws|secretsmanage[r]|arn:aw[s]|19528228596[7]|ap-southeast-[2]'
git grep -n -iE 'revolutionar[y]|cutting-edg[e]|seamles[s]|robus[t]|empowe[r]|leverag[e]|blazin[g]|Future roadma[p]|Why choos[e]' -- README.md docs
```

```text
b270eaa docs: map release claims to verification evidence
73a30f6 docs: explain payment guarantees and deployment options
a6687a0 docs: record local Compose load test rerun
66273f1 docs: record public release baseline audit
55d3ef3 Link live Render demo and record hosted checks
cd5f931 Build payments service and Render portfolio demo
1b5858a Correct payment recovery architecture findings
69e21e4 Record free DeepSeek model guardrails
```

## C. README claims

| Check | Result | Evidence |
| --- | --- | --- |
| C1. First screen | PASS | [README:1](../README.md#L1) leads with the invariant. Both headline results link to their evidence at [README:4](../README.md#L4) and [README:5](../README.md#L5). The live demo and wake note are at [README:7](../README.md#L7), followed by Docs at [README:9](../README.md#L9). This check covers the local README. |
| C2. Numeric claims | PASS | The table below maps the README claims to their evidence, including the Compose target and drops and the achieved native hold rate. The saved results support both benchmark figures. |
| C3. Invariant scope | PASS | [README:1](../README.md#L1) specifies one order per key, at most one active attempt, webhook deduplication, and manual review for double captures. The tests use a simulated provider and assert both captures are recorded with the first payment still linked. [Payment test](../tests/test_payments.py#L295) · [Webhook test](../tests/test_webhooks.py#L212) |
| C4. Limitations | PASS | [README:29](../README.md#L29) covers the fixed and read-only hosted demo, separate provider captures and manual review, and the local loopback single-worker benchmark. The older public README lacks this section. |
| C5. Raw dated benchmark evidence | PASS | [Commands and exit status](load_test_results.md#L116), [create console](load-test/2026-12-15/create-console.txt#L1), [create JSON](load-test/2026-12-15/create-summary.json#L76), and [replay console](load-test/2026-12-15/replay-console.txt#L1) exist. The 15 December create run began at `2026-12-15T07:13:26Z` and exited 99. Replay exited 0. |

First eight lines of the audited README

```markdown
Creates exactly one order per idempotency key and at most one active payment attempt per order under retries, deduplicates webhooks, and flags provider-side double captures for manual review.
[Order retries](tests/test_orders.py#L234) · [Payment attempts](tests/test_payments.py#L295) · [Duplicate webhooks](tests/test_webhooks.py#L141) · [Second capture](tests/test_webhooks.py#L212)

- [0 duplicate orders across 100 concurrent same-key requests](tests/test_orders.py#L234)
- **Compose order creation, one worker.** The hold measured **642 ms p95** at a **500 requests/s target**. k6 hit its **200-active-VU cap** on Docker Desktop (arm64) and dropped **11,684 of 74,999** scheduled iterations across the run. [Raw Compose output](docs/load_test_results.md#raw-k6-create-output) · [Run setup](docs/load_test_results.md#clean-compose-rerun-on-18-december-2026). The native run on 12 December 2026 measured **5.88 ms p95 at 500 requests/s with zero drops**, and the Compose result is specific to Docker Desktop’s virtualized environment. [Native results](docs/load_test_results.md#results)

[Live demo](https://payments-service-dp3k.onrender.com/) · Render’s free instance can take about a minute to wake after inactivity. [Deployment record](SOLUTION.md#render-portfolio-demo-on-15-december-2026) · [Free service limits](https://render.com/docs/free)

```

| Claim | Proving file and line | Exists? |
| --- | --- | --- |
| One order per key. Zero duplicates across 100 same-key concurrent requests. | [test_orders.py:234](../tests/test_orders.py#L234) gathers 100 POSTs, asserts all `201` with identical body bytes, and queries PostgreSQL for exactly one order. A7 included this test. | Yes |
| At most one active payment attempt per order under retries. | [test_payments.py:295](../tests/test_payments.py#L295) asserts one provider call and one attempt after same-key and different-key concurrency. The database enforces uniqueness for active attempts. [Migration:144](../alembic/versions/0001_initial_payment_schema.py#L144) | Yes |
| Second distinct capture flags manual review and preserves the first payment. | [test_webhooks.py:212](../tests/test_webhooks.py#L212) asserts both rows, the first linked payment, and the warning. | Yes |
| One worker on Compose (arm64). The hold measured 642 ms p95 at a target of 500 requests/s. k6 hit its 200-active-VU cap and dropped 11,684 of 74,999 scheduled iterations across the run. | [Rerun setup and results](load_test_results.md#L286) and [raw k6 output](load_test_results.md#L338). The raw hold p95 is 642.24 ms. Completed and dropped iterations total 63,315 + 11,684 = 74,999. | Yes |
| The 12 December 2026 native hold measured 5.88 ms p95 at 500 requests/s with zero drops. | [Dated results](load_test_results.md#L45) and raw k6 data for [hold p95 of 5.886 ms](load-test/2026-12-12/create-summary.json#L114), [60,000 hold requests](load-test/2026-12-12/create-summary.json#L95), and [dropped iterations](load-test/2026-12-12/create-summary.json#L77). The [hold](../k6/load_test.js#L30) lasted 120 seconds. | Yes |
| First Render request after inactivity can take about one minute. | [Render free.md, line 53](https://render.com/docs/free.md#spinning-down-on-idle) is the provider's estimate. The deployment record identifies the service as Free. [SOLUTION.md:213](../SOLUTION.md#L213) | Yes |
| One demo startup scenario, identical `201` responses, and one persisted order. | [Demo scenario:40](../app/demo/server.py#L40) and [demo_smoke.sh:51](../tests/demo_smoke.sh#L51). A2 returned these values from the live service. | Yes |
| Local full API defaults to loopback port `8000`. | [compose.yaml:49](../compose.yaml#L49) and A5. | Yes |
| Standalone demo can use port `8080`, PostgreSQL 15 over a socket, and zero supplied credentials. | [start-demo.sh:4](../deploy/start-demo.sh#L4) reads `PORT`. [Dockerfile.demo:4](../Dockerfile.demo#L4) installs PostgreSQL 15. [start-demo.sh:25](../deploy/start-demo.sh#L25) creates the private socket and uses peer auth. A6 exercised an explicit port with no supplied credentials. | Yes |
| One Free Render web service. | [SOLUTION.md:213](../SOLUTION.md#L213) records the deployment and links to its deploy entry. | Yes |

## D. Architecture

| Check | Result | Evidence |
| --- | --- | --- |
| D1. Diagram follows actual routes, idempotency, services, adapter and scheduler | PASS | [ARCHITECTURE.md:5](ARCHITECTURE.md#L5) shows the payment endpoint within the orders router, a distinct path for signed webhooks, and scheduled reconciliation when enabled. [Full app:111](../app/main.py#L111) · [Scheduler:51](../app/main.py#L51) |
| D2. Real tables and transaction boundaries | PASS | The six table names came from [Alembic migration 0001](../alembic/versions/0001_initial_payment_schema.py#L23). Local payment reservation, the outside-transaction provider call and the subsequent write follow [payments.py:186](../app/services/payments.py#L186). Reconciling stale orders claims a lease before the provider call. [reconciliation.py:426](../app/services/reconciliation.py#L426) |
| D3. Render, caption, and ASCII fallback | PASS | Extracted the Mermaid block and rendered it to SVG with `mmdc` 11.14.0. The rendered XML contained the API, schema and adapter labels. The [caption](ARCHITECTURE.md#L72) explains dashed edges and the [ASCII fallback](ARCHITECTURE.md#L78) spans five lines. |

## E. Release gate

| Check | Result | Evidence |
| --- | --- | --- |
| E1. Readiness to link on a resume | PASS | The README states the measured results and explains their environments. The claims match the saved evidence. The native run exited **0** and is the design-threshold reference. The informational Compose run exited **99** and missed the latency, hold-count, and dropped-iteration thresholds. [Native results](load_test_results.md#results) · [Raw Compose output](load_test_results.md#raw-k6-create-output) · [k6 thresholds](../k6/load_test.js#L49) |

**GREEN.** The local README and existing live demo meet the release gate.
