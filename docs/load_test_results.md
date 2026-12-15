# Local order load test, 12 December 2026

## Environment

- API, PostgreSQL and k6 ran on the same macOS 27.0.1 host with an Apple M4
  (4 performance cores, 6 efficiency cores) and 16 GiB RAM.
- Grafana k6 1.6.1 (darwin/arm64), CPython 3.11.15, Uvicorn 0.56.0,
  FastAPI 0.166.0, SQLAlchemy 2.0.59 and psycopg2-binary 2.9.13.
- One Uvicorn worker on loopback, with application JSON logs enabled and
  Uvicorn access logs disabled. The default SQLAlchemy QueuePool had 5 pooled
  connections, 10 overflow connections, a 30-second pool timeout and pre-ping
  enabled.
- A disposable local PostgreSQL 18.3 database on loopback under Alembic
  revision `0001`. PostgreSQL used 100 max connections, 128 MiB shared buffers,
  `fsync=on` and `synchronous_commit=on`. The benchmark connection used the
  cluster's India time zone.
- Provider and admin configuration were blank and the reconciliation scheduler
  was off. The test exercised only the create and replay database paths.

## Commands

From the repository root, with the disposable native PostgreSQL cluster
listening on port 55491 and an empty `payments_load` database:

```sh
export DATABASE_URL="postgresql+psycopg2://$(id -un)@127.0.0.1:55491/payments_load"
export RAZORPAY_KEY_ID= RAZORPAY_KEY_SECRET= RAZORPAY_WEBHOOK_SECRET= ADMIN_TOKEN=
export RECONCILIATION_ENABLED=false
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 58091 --workers 1 --no-access-log
```

With the [official k6 1.6.1 binary](https://github.com/grafana/k6/releases/tag/v1.6.1)
on PATH, run these commands sequentially from a second terminal. The measured
run used the same binary by absolute path and initially wrote the summaries to
a temporary directory.

```sh
K6_NO_USAGE_REPORT=true MODE=replay BASE_URL=http://127.0.0.1:58091 \
  k6 run --quiet --summary-export replay-summary.json k6/load_test.js
K6_NO_USAGE_REPORT=true MODE=create BASE_URL=http://127.0.0.1:58091 \
  k6 run --quiet --summary-export create-summary.json k6/load_test.js
```

## Results

Replay started at 17:56 India time. Create ran from 17:57 to 18:00 India time.
Both k6 commands exited 0.

| Workload | Measured requests | Achieved requests/s | p95 | p99 | HTTP failures | Dropped |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Create ramp and hold | 74,999 | 416.66 | 4.83 ms | 38.36 ms | 0 / 74,999 (0%) | 0 |
| Create hold | 60,000 | 500.00 | 5.88 ms | 45.52 ms | 0 / 60,000 (0%) | 0 |
| Replay | 3,000 | 100.00 | 4.11 ms | 4.96 ms | 0 / 3,000 (0%) | 0 |

The create p95 and HTTP failure thresholds passed both overall and during
the hold. Phase throughput uses the measured count divided by the phase's
scheduled duration. The k6 console rate for the hold divides by the full
ramp-plus-hold time. Replay's 20 setup requests are excluded from the table.

PostgreSQL stored 74,999 create-run orders and 20 replay-run orders, with
14,999 distinct ramp keys, 60,000 distinct hold keys and 20 distinct replay
keys. All 75,019 keys were complete with cached HTTP 201 responses. The 3,000
measured replays returned HTTP 201 and matched their respective warmup bodies
byte for byte. The database contained zero payment attempts and provider
payments.

Raw k6 exports for the measured runs are available for
[create](load-test/2026-12-12/create-summary.json) and
[replay](load-test/2026-12-12/replay-summary.json). The legacy JSON export's
threshold booleans are failure flags. Both runs passed on the first measured
configuration, so no performance tuning was needed.

The results apply to this local create and replay workload. Hosted CI, hosted
latency and real Razorpay test-mode reconciliation and webhook delivery were
outside the measured run.
