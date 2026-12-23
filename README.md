Creates exactly one order per idempotency key and at most one active payment attempt per order under retries, deduplicates webhooks, and flags provider-side double captures for manual review.
[Order retries](tests/test_orders.py#L234) · [Payment attempts](tests/test_payments.py#L295) · [Duplicate webhooks](tests/test_webhooks.py#L141) · [Second capture](tests/test_webhooks.py#L212)

- [0 duplicate orders across 100 concurrent same-key requests](tests/test_orders.py#L234)
- **Compose order creation, one worker.** The hold measured **642 ms p95** at a **500 requests/s target**. k6 hit its **200-active-VU cap** on Docker Desktop (arm64) and dropped **11,684 of 74,999** scheduled iterations across the run. The native run on 12 December 2026 measured **5.88 ms p95 at 500 requests/s with zero drops**, and the Compose result is specific to Docker Desktop’s virtualized environment. [Benchmark evidence](#benchmark-evidence)

[Live demo](https://payments-service-dp3k.onrender.com/) · Render’s free instance can take about a minute to wake after inactivity. [Render setup](#deploy-to-render) · [Free service limits](https://render.com/docs/free)

## Architecture

```mermaid
flowchart LR
  Client --> API[FastAPI]
  API --> Orders[Orders and idempotency]
  API --> Payments[Payment attempts]
  Orders --> DB[(PostgreSQL)]
  Payments -->|Reserve attempt| DB
  Payments -->|After commit| Razorpay
  Razorpay -->|Signed events| Webhooks[Webhook inbox]
  Webhooks --> DB
  Reconcile[Reconciliation] -->|Claim lease and apply results| DB
  Reconcile -->|After lease commit| Razorpay
```

Payment creation commits a reservation before calling Razorpay and records the result in a fresh transaction. Reconciliation checks stale orders and replays verified inbox events. [Payment flow](app/services/payments.py#L186) · [Reconciliation](app/services/reconciliation.py#L426) · [Database schema](alembic/versions/0001_initial_payment_schema.py#L23)

## What the live demo is (and isn't)

The Render demo runs one fixed scenario against PostgreSQL at startup. It creates an order, replays the same request with an identical `201` response, links a simulated provider order, and records a simulated capture that moves the order to `PAID`. [Scenario](app/demo/server.py#L40) · [Startup](app/demo/server.py#L115)

The walkthrough is read-only. Clicking **Replay request** displays the saved response. The public app exposes no POST, admin, or webhook route. To send your own `POST /orders` and exercise the payment flow, run the full API with Docker Compose and Razorpay Test Mode. [Browser controls](app/demo/demo.js#L25) · [Public route checks](tests/demo_smoke.sh#L69) · [Compose API](compose.yaml#L40)

## Deployment options

| Option | How to use it |
| --- | --- |
| **Full local stack (start here for the API)** | Copy the [environment template](.env.example) to `.env` and set the database connection. For payments and webhooks, set the Razorpay Test Mode key ID, key secret, and webhook secret. Run `docker compose up --build --wait api`. The [base Compose stack](compose.yaml#L32) applies migrations and serves the [full API](Dockerfile#L24) on `127.0.0.1:8000` by default. |
| Live demo on Render | Open the [walkthrough](https://payments-service-dp3k.onrender.com/) to inspect the fixed scenario. It runs from the [demo Dockerfile](Dockerfile.demo) using the [Render settings](#deploy-to-render). |
| Production-style Linux host (advanced, Test Mode) | The [deploy script](deploy/deploy.sh#L12) combines the base stack with an [overlay](compose.deploy.yaml#L8) that adds Caddy HTTPS and enables scheduled reconciliation. |

## Known limitations

- The hosted demo is a fixed, read-only walkthrough with no public POST, admin, or webhook route. The full API and payment flow run via Docker Compose with Razorpay Test Mode. [Demo route checks](tests/demo_smoke.sh#L69) · [Local setup](#deployment-options)
- The service records a second distinct provider capture, keeps the first capture on the order, and flags the second for manual review. Preventing the second capture at the provider is outside the service’s control. [Second-capture test](tests/test_webhooks.py#L212)
- The benchmark uses local loopback, one Uvicorn worker, and blank provider settings. The 100-request test sends requests in-process to one FastAPI instance backed by PostgreSQL. Multi-worker behavior and concurrency over a real network remain unverified. [Benchmark environment](#benchmark-evidence) · [Test client](tests/conftest.py#L19) · [Concurrency test](tests/test_orders.py#L234)
- On Apple Silicon, the Compose p95 includes Docker Desktop’s VM and network forwarding. The native loopback run is the reference for design performance. [Docker Desktop networking](https://docs.docker.com/desktop/features/networking/#overview) · [Native results](docs/load-test/2026-12-12/create-summary.json)

## Run the portfolio demo

```sh
docker build -f Dockerfile.demo -t payments-portfolio .
docker run --rm -e PORT=8080 -p 127.0.0.1:8080:8080 payments-portfolio
```

Open [localhost:8080](http://localhost:8080). The UI shows the original and replayed responses, one persisted order, and a simulated capture. The database is rebuilt on startup. The demo uses a local PostgreSQL 15 socket and requires zero credentials. The demo UI and evidence are read-only.

## Deploy to Render

Create one **Free Web Service** from this repository on `main`. Choose **Docker**, leave the root directory and Docker command at their defaults, set the Dockerfile path to `./Dockerfile.demo`, and set the health check path to `/health`. The container uses Render's `PORT`. Leave environment variables and disks empty. [Render Docker guide](https://render.com/docs/docker) · [Free service limits](https://render.com/docs/free)

Open the service URL and check `/health`. Free services sleep after idle time, so the first request can take about a minute. At each boot the service applies Alembic and runs the fixed scenario before accepting requests.

Run the local container check with `bash tests/demo_smoke.sh`. For the separate Compose deployment with Razorpay Test Mode, see [deployment options](#deployment-options).

## Benchmark evidence

Both runs used k6 1.6.1, loopback, one Uvicorn worker, and blank provider settings. The [create script](k6/load_test.js#L19) ramps for 60 seconds and targets 500 requests/s for the 120-second hold. Dropped iterations below cover the full run.

| Environment | Hold p95 | Hold requests | Dropped iterations | k6 exit |
| --- | ---: | ---: | ---: | ---: |
| Native macOS (arm64), 12 Dec 2026 | 5.88 ms | 60,000 of 60,000 | 0 | 0 |
| Docker Desktop Compose (arm64), 18 Dec 2026 | 642.24 ms | 48,316 of 60,000 | 11,684 of 74,999 | 99 |

[Native create export](docs/load-test/2026-12-12/create-summary.json) · [Native replay export](docs/load-test/2026-12-12/replay-summary.json)

<details>
<summary>18 Dec Compose k6 threshold output</summary>

```text
    dropped_iterations
    ✗ 'count==0' count=11684

    http_req_duration
    ✗ 'p(95)<200' p(95)=632ms

      {scenario:create_hold}
      ✗ 'p(95)<200' p(95)=642.24ms

    http_req_failed
    ✓ 'rate<0.01' rate=0.00%

      {scenario:create_hold}
      ✓ 'rate<0.01' rate=0.00%

    http_reqs{scenario:create_hold}
    ✗ 'count==60000' count=48316
```

</details>
