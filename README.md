Creates exactly one order per idempotency key and at most one active payment attempt per order under retries, deduplicates webhooks, and flags provider-side double captures for manual review.
[Order retries](tests/test_orders.py#L234) · [Payment attempts](tests/test_payments.py#L295) · [Duplicate webhooks](tests/test_webhooks.py#L141) · [Second capture](tests/test_webhooks.py#L212)

- [0 duplicate orders across 100 concurrent same-key requests](tests/test_orders.py#L234)
- **Compose order creation, one worker.** The hold measured **642 ms p95** at a **500 requests/s target**. k6 hit its **200-active-VU cap** on Docker Desktop (arm64) and dropped **11,684 of 74,999** scheduled iterations across the run. [Raw Compose output](docs/load_test_results.md#raw-k6-create-output) · [Run setup](docs/load_test_results.md#clean-compose-rerun-on-18-december-2026). The native run on 12 December 2026 measured **5.88 ms p95 at 500 requests/s with zero drops**, and the Compose result is specific to Docker Desktop’s virtualized environment. [Native results](docs/load_test_results.md#results)

[Live demo](https://payments-service-dp3k.onrender.com/) · Render’s free instance can take about a minute to wake after inactivity. [Deployment record](SOLUTION.md#render-portfolio-demo-on-15-december-2026) · [Free service limits](https://render.com/docs/free)

## Docs

- [Architecture diagram](docs/ARCHITECTURE.md) · [Design notes](SOLUTION.md#architecture-design)
- [Dual-write failures and recovery](SOLUTION.md#4-dual-write-failure-matrix)
- Benchmark results · [Native](docs/load_test_results.md#results) · [Docker Compose](docs/load_test_results.md#clean-compose-rerun-on-18-december-2026)
- [Release checklist](docs/RELEASE_CHECKLIST.md)

## What the live demo is (and isn't)

The Render demo runs one fixed scenario against PostgreSQL at startup. It creates an order, replays the same request with an identical `201` response, links a simulated provider order, and records a simulated capture that moves the order to `PAID`. [Scenario](app/demo/server.py#L40) · [Startup](app/demo/server.py#L115)

The walkthrough is read-only. Clicking **Replay request** displays the saved response. The public app exposes no POST, admin, or webhook route. To send your own `POST /orders` and exercise the payment flow, run the full API with Docker Compose and Razorpay Test Mode. [Browser controls](app/demo/demo.js#L25) · [Public route checks](tests/demo_smoke.sh#L69) · [Compose API](compose.yaml#L40) · [Test Mode setup](docs/deploy.md#compose-deployment-with-razorpay-test-mode)

## Deployment options

| Option | How to use it |
| --- | --- |
| **Full local stack (start here for the API)** | Use the [environment template](.env.example) to set the database connection and [Razorpay Test Mode settings](docs/deploy.md#before-launching) in a local `.env`. Run `docker compose up --build --wait api`. The [base Compose stack](compose.yaml#L32) applies migrations and serves the [full API](Dockerfile#L24) on `127.0.0.1:8000` by default. |
| Live demo on Render | Open the [walkthrough](https://payments-service-dp3k.onrender.com/) to inspect the fixed scenario. It runs from the [demo Dockerfile](Dockerfile.demo) using the [Render settings](#deploy-to-render). |
| Production-style Linux host (advanced, Test Mode) | Follow the [deployment guide](docs/deploy.md#compose-deployment-with-razorpay-test-mode). The [deploy script](deploy/deploy.sh#L12) combines the base stack with an [overlay](compose.deploy.yaml#L8) that adds Caddy HTTPS and enables scheduled reconciliation. |

## Known limitations

- The hosted demo is a fixed, read-only walkthrough with no public POST, admin, or webhook route. The full API and payment flow run via Docker Compose with Razorpay Test Mode. [Demo route checks](tests/demo_smoke.sh#L69) · [Test Mode setup](docs/deploy.md#compose-deployment-with-razorpay-test-mode)
- The service records a second distinct provider capture, keeps the first capture on the order, and flags the second for manual review. Preventing the second capture at the provider is outside the service’s control. [Second-capture test](tests/test_webhooks.py#L212)
- The benchmark uses local loopback, one Uvicorn worker, and blank provider settings. The 100-request test sends requests in-process to one FastAPI instance backed by PostgreSQL. Multi-worker behavior and concurrency over a real network remain unverified. [Benchmark environment](docs/load_test_results.md#clean-compose-rerun-on-18-december-2026) · [Test client](tests/conftest.py#L19) · [Concurrency test](tests/test_orders.py#L234)
- On Apple Silicon, the Compose p95 includes Docker Desktop’s VM and network forwarding. The native loopback run is the reference for design performance. [Docker Desktop networking](https://docs.docker.com/desktop/features/networking/#overview) · [Native results](docs/load_test_results.md#results)

## Run the portfolio demo

```sh
docker build -f Dockerfile.demo -t payments-portfolio .
docker run --rm -e PORT=8080 -p 127.0.0.1:8080:8080 payments-portfolio
```

Open [localhost:8080](http://localhost:8080). The UI shows the original and replayed responses, one persisted order, and a simulated capture. The database is rebuilt on startup. The demo uses a local PostgreSQL 15 socket and requires zero credentials. The demo UI and evidence are read-only.

## Deploy to Render

Create one **Free Web Service** from this repository on `main`. Choose **Docker**, leave the root directory and Docker command at their defaults, set the Dockerfile path to `./Dockerfile.demo`, and set the health check path to `/health`. The container uses Render's `PORT`. Leave environment variables and disks empty. [Render Docker guide](https://render.com/docs/docker) · [Free service limits](https://render.com/docs/free)

Open the service URL and check `/health`. Free services sleep after idle time, so the first request can take about a minute. At each boot the service applies Alembic and runs the fixed scenario before accepting requests.

Run the local container check with `bash tests/demo_smoke.sh`. For the separate Compose deployment with Razorpay Test Mode, see the [deployment guide](docs/deploy.md). The [design and work log](SOLUTION.md) describes the service's transaction boundaries and failure recovery.
