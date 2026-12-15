# Local order load test

Start PostgreSQL and an isolated API on loopback with a disposable database.
Keep the provider credentials and admin token blank, disable reconciliation,
and keep application JSON logging enabled. The Compose stack works with a
separate project name and local database credentials. A native single-worker
setup is shown in the [measured results](../docs/load_test_results.md).

Run the modes sequentially using Grafana k6:

```sh
K6_NO_USAGE_REPORT=true MODE=create BASE_URL=http://127.0.0.1:8000 \
  k6 run --quiet --summary-export create-summary.json k6/load_test.js
K6_NO_USAGE_REPORT=true MODE=replay BASE_URL=http://127.0.0.1:8000 \
  k6 run --quiet --summary-export replay-summary.json k6/load_test.js
```

The create workload starts at 0 requests/s, reaches 500 requests/s over 60
seconds, and holds at 500 requests/s for 120 seconds. One iteration sends one
`POST /orders`. Random run prefixes and scenario iteration numbers produce
distinct idempotency keys. k6 checks p95 < 200 ms and < 1% unexpected HTTP
statuses or transport failures both overall and during the hold. The hold
must record exactly 60,000 HTTP requests and k6 must report zero dropped
iterations. HTTP 201 is the only expected response.

Replay setup creates one order per virtual user and saves the exact binary
response. The measured replay sends 100 requests/s for 30 seconds. Each virtual
user reuses its own warmed key and checks both the status and response bytes.
Use the `scenario:replay` metrics to exclude setup. The command must record
3,000 measured requests, all checks passing and zero dropped iterations.

The console prints a run ID, also used as `orders.customer_id` and the
idempotency key prefix. Check persisted order and key counts to distinguish
creation from replay. Compute achieved hold rate using the tagged request
count divided by 120 seconds. The tagged rate that k6 prints uses the entire
test duration, including the ramp.
