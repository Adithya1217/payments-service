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

## Compose rerun on 15 December 2026

**Scope:** local loopback, single Uvicorn worker, provider config blank.

k6 1.6.1 ran on macOS 27.0.1 (Apple Silicon, 16 GiB RAM) against the isolated
Compose API on Linux arm64. The API used Python 3.11.18, Uvicorn 0.56.0,
FastAPI 0.166.0, SQLAlchemy 2.0.59 and psycopg2-binary 2.9.13. It used application
JSON logs with Uvicorn access logs disabled. PostgreSQL 15.20 was at Alembic
revision `0001` with `fsync=on` and `synchronous_commit=on`. Admin settings
were blank and reconciliation was disabled. The Compose project used a
disposable database and bound the API's published port to `127.0.0.1`.

### Measured results

The 15 December Compose create run failed its k6 thresholds.

| Workload | Measured requests | Requests/s | p95 | p99 | HTTP failures | Dropped |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Create ramp and hold | 74,618 | 414.538 | 270.595 ms | 436.359 ms | 0 / 74,618 (0.00%) | 382 |
| Create hold | 59,619 | 496.825 | 291.682 ms | 460.097 ms | 0 / 59,619 (0.00%) | Included in total |
| Replay | 3,000 | 100.000 | 4.380 ms | 5.991 ms | 0 / 3,000 (0.00%) | 0 |

The create command exited 99. The overall and hold p95 exceeded 200 ms, the hold
missed its 60,000-request threshold, and k6 recorded
382 dropped iterations across ramp and hold.
k6 reported reaching its 200 active virtual users during the hold. HTTP failure
thresholds passed. Replay met all thresholds. All 3,000 measured replays returned
HTTP 201 and matched the warmed response bytes.

Overall create throughput uses k6's measured rate. The hold rate divides
59,619 requests by 120 scheduled seconds. k6's tagged hold rate of
331.211 requests/s uses the full ramp-plus-hold runtime. Replay
throughput uses 30 scheduled seconds and excludes 20 setup requests.

PostgreSQL stored 74,618 create-run orders and 20 replay-run orders. All 74,638
benchmark keys were completed with cached HTTP 201 responses. The benchmark
recorded zero provider payments and payment attempts.

### Commands and exit status

Run from the repository root with disposable local database credentials. The JSON exports are byte-identical to k6's output. The console transcripts
omit only trailing terminal spaces and blank lines at the end.

~~~sh
docker compose --env-file /dev/null -f compose.yaml -p payments-step5-33d9e4b7 --profile test run --build --rm -T test pytest -v -p no:cacheprovider tests/test_orders.py::test_100_concurrent_requests_create_one_order
docker compose --env-file /dev/null -f compose.yaml -p payments-step5-33d9e4b7 up --build --wait --wait-timeout 90 api
env MODE=create K6_NO_USAGE_REPORT=true BASE_URL=http://127.0.0.1:57862 NO_PROXY=127.0.0.1 no_proxy=127.0.0.1 /private/tmp/payments-m56.E2My3G/k6-v1.6.1-macos-arm64/k6 run --quiet --summary-export /private/tmp/payments-release-step5.f2OU6Q/create-summary.json k6/load_test.js
env MODE=replay K6_NO_USAGE_REPORT=true BASE_URL=http://127.0.0.1:57862 NO_PROXY=127.0.0.1 no_proxy=127.0.0.1 /private/tmp/payments-m56.E2My3G/k6-v1.6.1-macos-arm64/k6 run --quiet --summary-export /private/tmp/payments-release-step5.f2OU6Q/replay-summary.json k6/load_test.js
docker compose --env-file /dev/null -f compose.yaml -p payments-step5-33d9e4b7 down --volumes --remove-orphans
~~~

| Check | Start (UTC) | End (UTC) | Exit |
| --- | --- | --- | ---: |
| Compose config | 2026-12-15T07:13:12Z | 2026-12-15T07:13:12Z | 0 |
| 100-request pytest | 2026-12-15T07:13:12Z | 2026-12-15T07:13:20Z | 0 |
| Compose startup | 2026-12-15T07:13:20Z | 2026-12-15T07:13:25Z | 0 |
| Effective API settings | 2026-12-15T07:13:25Z | 2026-12-15T07:13:26Z | 0 |
| Loopback health | 2026-12-15T07:13:26Z | 2026-12-15T07:13:26Z | 0 |
| PostgreSQL settings | 2026-12-15T07:13:26Z | 2026-12-15T07:13:26Z | 0 |
| k6 version | 2026-12-15T07:13:26Z | 2026-12-15T07:13:26Z | 0 |
| k6 create ramp and hold | 2026-12-15T07:13:26Z | 2026-12-15T07:16:26Z | 99 |
| k6 replay | 2026-12-15T07:16:26Z | 2026-12-15T07:16:56Z | 0 |
| PostgreSQL persistence | 2026-12-15T07:16:56Z | 2026-12-15T07:16:56Z | 0 |
| Compose teardown | 2026-12-15T07:16:56Z | 2026-12-15T07:16:57Z | 0 |

Focused PostgreSQL test output:

~~~text
tests/test_orders.py::test_100_concurrent_requests_create_one_order PASSED [100%]

============================== 1 passed in 0.19s ===============================
~~~

Persisted counts by benchmark run:

~~~text
customer_id        | orders
---------------------------+--------
 m6-2qMJywytUmsP30vPRLMnEg |  74618
 m6-7DMHs74HMNnw7ZDlFKIVeg |     20
(2 rows)

              key_prefix               | distinct_keys | completed_201
---------------------------------------+---------------+---------------
 m6-2qMJywytUmsP30vPRLMnEg-create_hold |         59619 |         59619
 m6-2qMJywytUmsP30vPRLMnEg-create_ramp |         14999 |         14999
 m6-7DMHs74HMNnw7ZDlFKIVeg-replay      |            20 |            20
(3 rows)

 payment_attempts | provider_payments
------------------+-------------------
                0 |                 0
(1 row)
~~~

#### Create k6 output

[Console](load-test/2026-12-15/create-console.txt) · [JSON export](load-test/2026-12-15/create-summary.json)

~~~text
time="2026-12-15T12:43:26+05:30" level=info msg="Run ID m6-2qMJywytUmsP30vPRLMnEg" source=console
time="2026-12-15T12:45:19+05:30" level=warning msg="Insufficient VUs, reached 200 active VUs and cannot initialize more" executor=constant-arrival-rate scenario=create_hold


  █ THRESHOLDS

    dropped_iterations
    ✗ 'count==0' count=382

    http_req_duration
    ✗ 'p(95)<200' p(95)=270.59ms

      {scenario:create_hold}
      ✗ 'p(95)<200' p(95)=291.68ms

    http_req_failed
    ✓ 'rate<0.01' rate=0.00%

      {scenario:create_hold}
      ✓ 'rate<0.01' rate=0.00%

    http_reqs{scenario:create_hold}
    ✗ 'count==60000' count=59619


  █ TOTAL RESULTS

    HTTP
    http_req_duration..............: avg=31.51ms min=1.3ms  med=1.7ms  max=691.34ms p(95)=270.59ms p(99)=436.35ms
      { expected_response:true }...: avg=31.51ms min=1.3ms  med=1.7ms  max=691.34ms p(95)=270.59ms p(99)=436.35ms
      { scenario:create_hold }.....: avg=35.64ms min=1.3ms  med=1.65ms max=691.34ms p(95)=291.68ms p(99)=460.09ms
    http_req_failed................: 0.00% 0 out of 74618
      { scenario:create_hold }.....: 0.00% 0 out of 59619
    http_reqs......................: 74618 414.537529/s
      { scenario:create_hold }.....: 59619 331.211141/s

    EXECUTION
    dropped_iterations.............: 382   2.122187/s
    iteration_duration.............: avg=31.64ms min=1.37ms med=1.84ms max=691.48ms p(95)=270.72ms p(99)=436.47ms
    iterations.....................: 74618 414.537529/s
    vus............................: 1     min=0          max=200
    vus_max........................: 350   min=350        max=350

    NETWORK
    data_received..................: 28 MB 155 kB/s
    data_sent......................: 20 MB 113 kB/s



time="2026-12-15T12:46:26+05:30" level=error msg="thresholds on metrics 'dropped_iterations, http_req_duration, http_req_duration{scenario:create_hold}, http_reqs{scenario:create_hold}' have been crossed"
~~~

#### Replay k6 output

[Console](load-test/2026-12-15/replay-console.txt) · [JSON export](load-test/2026-12-15/replay-summary.json)

~~~text
time="2026-12-15T12:46:26+05:30" level=info msg="Run ID m6-7DMHs74HMNnw7ZDlFKIVeg" source=console


  █ THRESHOLDS

    checks{scenario:replay}
    ✓ 'rate==1' rate=100.00%

    dropped_iterations
    ✓ 'count==0' count=0

    http_req_duration{scenario:replay}
    ✓ 'p(99)>=0' p(99)=5.99ms

    http_req_failed{scenario:replay}
    ✓ 'rate<0.01' rate=0.00%

    http_reqs{scenario:replay}
    ✓ 'count==3000' count=3000


  █ TOTAL RESULTS

    checks_total.......: 6000    199.726029/s
    checks_succeeded...: 100.00% 6000 out of 6000
    checks_failed......: 0.00%   0 out of 6000

    ✓ replay returns 201
    ✓ replay matches warmup bytes

    HTTP
    http_req_duration..............: avg=3.05ms min=1.35ms med=3.09ms max=34.45ms p(95)=4.35ms p(99)=5.98ms
      { expected_response:true }...: avg=3.05ms min=1.35ms med=3.09ms max=34.45ms p(95)=4.35ms p(99)=5.98ms
      { scenario:replay }..........: avg=3.06ms min=1.35ms med=3.09ms max=34.45ms p(95)=4.38ms p(99)=5.99ms
    http_req_failed................: 0.00%  0 out of 3020
      { scenario:replay }..........: 0.00%  0 out of 3000
    http_reqs......................: 3020   100.528768/s
      { scenario:replay }..........: 3000   99.863015/s

    EXECUTION
    dropped_iterations.............: 0      0/s
    iteration_duration.............: avg=3.42ms min=1.58ms med=3.44ms max=34.87ms p(95)=4.79ms p(99)=6.37ms
    iterations.....................: 3000   99.863015/s
    vus............................: 0      min=0         max=0
    vus_max........................: 20     min=20        max=20

    NETWORK
    data_received..................: 1.1 MB 38 kB/s
    data_sent......................: 796 kB 27 kB/s
~~~

## Clean Compose rerun on 18 December 2026

Grafana k6 1.6.1 ran on macOS 27.0.1 (arm64) against the full Compose API on
loopback port 8000. A fresh project volume was migrated to Alembic revision
`0001 (head)`. Only PostgreSQL 15.20 and the single Uvicorn API worker were
running in the benchmark project. PostgreSQL used `fsync=on` and
`synchronous_commit=on`. The test profile and demo were inactive, the
reconciliation scheduler was disabled, and provider and admin config were
blank. The API health probe returned `{"status":"ok","db":"ok"}`.

The [unchanged create workload](../k6/load_test.js#L19) ramps to 500 requests/s
over 60 seconds and offers 500 requests/s for the 120-second hold. k6 started
at `2026-12-18T07:47:46Z`, finished at `2026-12-18T07:50:47Z`, and exited **99**.

| Workload | Requests | Requests/s | p95 | p99 | HTTP failures |
| --- | ---: | ---: | ---: | ---: | ---: |
| Create ramp and hold | 63,315 | 351.05 | 632 ms | 688.85 ms | 0 / 63,315 |
| Create hold | 48,316 of 60,000 | 402.63 | 642.24 ms | 700.45 ms | 0 / 48,316 |

The hold rate divides 48,316 requests by the 120 scheduled seconds. The tagged
k6 rate in the output uses the full ramp-plus-hold runtime. The hold reached
k6's 200-active-VU cap. k6 dropped 11,684 of the run's 74,999 scheduled
iterations (15.58%). The overall and hold p95 both exceeded 200 ms, the hold
missed the 60,000-request threshold, and dropped iterations exceeded zero.
Both HTTP failure-rate thresholds passed.

### Rerun commands

From the repository root, with disposable `DATABASE_URL` and
`POSTGRES_PASSWORD` values exported and `COMPOSE_PROFILES` unset. The first
command brought down the default Compose project if present. The named
benchmark project used a new database volume.

~~~sh
docker compose --env-file /dev/null -f compose.yaml -p payments-service down
docker compose --env-file /dev/null -f compose.yaml -p payments-release-rerun down
docker compose --env-file /dev/null -f compose.yaml -p payments-release-rerun up -d --wait --wait-timeout 60 db
docker compose --env-file /dev/null -f compose.yaml -p payments-release-rerun run --build --rm --no-deps -T migrate
docker compose --env-file /dev/null -f compose.yaml -p payments-release-rerun up -d --no-deps --wait --wait-timeout 60 api
curl -fsS --max-time 10 http://localhost:8000/health
~~~

The script requires a numeric loopback address, so k6 used `127.0.0.1` on
the same port. `k6_bin` points to the k6 executable. `run_dir` points to a
temporary directory containing `k6-config.json` with `{}`.

~~~sh
env -i PATH="$PATH" MODE=create K6_NO_USAGE_REPORT=true BASE_URL=http://127.0.0.1:8000 \
  "$k6_bin" run --config "$run_dir/k6-config.json" --quiet \
  --summary-export "$run_dir/create-summary.json" k6/load_test.js
~~~

### Raw k6 create output

Trailing spaces on the two console headings were trimmed.

~~~text
time="2026-12-18T13:17:47+05:30" level=info msg="Run ID m6-a6_ZBMGHYkvBctvj6OsVOQ" source=console
time="2026-12-18T13:18:50+05:30" level=warning msg="Insufficient VUs, reached 200 active VUs and cannot initialize more" executor=constant-arrival-rate scenario=create_hold


  █ THRESHOLDS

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


  █ TOTAL RESULTS

    HTTP
    http_req_duration..............: avg=346ms    min=1.46ms  med=388.61ms max=929.22ms p(95)=632ms    p(99)=688.85ms
      { expected_response:true }...: avg=346ms    min=1.46ms  med=388.61ms max=929.22ms p(95)=632ms    p(99)=688.85ms
      { scenario:create_hold }.....: avg=451.51ms min=42.24ms med=421.32ms max=929.22ms p(95)=642.24ms p(99)=700.45ms
    http_req_failed................: 0.00% 0 out of 63315
      { scenario:create_hold }.....: 0.00% 0 out of 48316
    http_reqs......................: 63315 351.053736/s
      { scenario:create_hold }.....: 48316 267.890899/s

    EXECUTION
    dropped_iterations.............: 11684 64.782624/s
    iteration_duration.............: avg=346.1ms  min=1.5ms   med=388.68ms max=929.36ms p(95)=632.13ms p(99)=688.94ms
    iterations.....................: 63315 351.053736/s
    vus............................: 200   min=0          max=200
    vus_max........................: 350   min=350        max=350

    NETWORK
    data_received..................: 24 MB 131 kB/s
    data_sent......................: 17 MB 95 kB/s



time="2026-12-18T13:20:47+05:30" level=error msg="thresholds on metrics 'dropped_iterations, http_req_duration, http_req_duration{scenario:create_hold}, http_reqs{scenario:create_hold}' have been crossed"
~~~

Exit code: `99`.
