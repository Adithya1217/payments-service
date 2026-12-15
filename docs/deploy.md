# Demo deployment

## Public portfolio demo on Render

Follow the [README Render settings](../README.md#deploy-to-render) for a single Free Docker Web Service. The public app serves the walkthrough, its assets, `GET /demo/scenario`, and `GET /health`. PostgreSQL listens on a private Unix socket inside the container. The fixed synthetic payment uses the normal service transactions and event processor. The public app registers no order, admin, or webhook endpoints.

After deploy, substitute the assigned HTTPS service URL:

```sh
DEMO_URL=https://YOUR-SERVICE.onrender.com
curl -fsS "$DEMO_URL/health"
curl -fsS "$DEMO_URL/demo/scenario"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$DEMO_URL/orders"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$DEMO_URL/admin/reconcile"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$DEMO_URL/webhooks/razorpay"
```

Health should report `{"status":"ok","db":"ok"}`. The scenario should show two identical `201` responses, one order row, and a processed simulated capture with order status `PAID`. Each POST above should return `404`.

## Compose deployment with Razorpay Test Mode

### Before launching

1. Choose a Linux host and confirm that compute, persistent storage, public networking, and expected traffic fit the ₹0 out-of-pocket budget. Keep the demo local until hosting is available within that budget.
2. Choose the GitHub repository. Where your plan includes branch protection, protect `main` and require the `foundation` CI check. A private GitHub Free repository can use the workflow's existing `foundation` gate for release packaging. Before enabling hosted Actions, confirm included compute and artifact storage and block paid overage. If you already have a payment method on file, verify a zero-spend Actions budget with **Stop usage when budget limit is reached**. If you cannot verify the block, keep running the checks locally. Choose a free DNS hostname such as Duck DNS. [Branch protection availability](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches) · [GitHub budgets](https://docs.github.com/en/billing/how-tos/set-up-budgets) · [Duck DNS](https://www.duckdns.org/why.jsp)
3. Install Docker Engine, Compose v2 or later, Python 3, and Bash on the host. Point the hostname to its public IP and allow TCP 80/443 for Caddy. Restrict SSH to authorized operators and limit inbound access to trusted IPs. PostgreSQL stays in the Compose network and the API binds to host loopback.
4. Open Razorpay **Test Mode**. On the host, make `~/.config/payments/host.env` readable only by you. Use a randomly generated hexadecimal database password and a separate random admin token. Put test keys and the test webhook secret there after sign-in. Use single quotes around values containing Compose interpolation characters such as `$`. Keep this file outside the release directory.

```dotenv
POSTGRES_PASSWORD=
DATABASE_URL=postgresql+psycopg2://payments:REPLACE_WITH_DB_PASSWORD@db:5432/payments
ADMIN_TOKEN=
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
RAZORPAY_WEBHOOK_SECRET=
CADDY_HOST=
```

### Build and deploy

1. In GitHub Actions, run **Payments service CI** manually on `main` for the reviewed commit. The deployment job packages that commit only after the PostgreSQL suite and deployment smoke pass. The artifact is short-lived and contains the runtime source and its SHA-256 checksum. The workflow uses synthetic provider fixtures. Download the artifact from the successful run whose head SHA you intend to deploy. [Downloading a GitHub Actions artifact](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)
2. Transfer `payments.tar.gz` and `payments.tar.gz.sha256` over authenticated SSH/SFTP to a new directory named for that commit on the host. Verify the host key before transferring. In that directory, run:

```sh
sha256sum -c payments.tar.gz.sha256
tar -xzf payments.tar.gz
bash deploy/deploy.sh --check "$HOME/.config/payments/host.env"
time bash deploy/deploy.sh --apply "$HOME/.config/payments/host.env"
```

The same Compose project name, `payments-demo`, keeps PostgreSQL and Caddy state across releases. The script builds and validates the release, stops the old API, applies Alembic, then waits for API readiness and starts the HTTPS proxy. A migration failure leaves the API stopped. Recover by diagnosing the migration and rerunning the same release after correction. Keep the previous release and a secure PostgreSQL backup before changing schema. Use the prior release only after confirming schema compatibility. Preserve the Compose volumes when stopping or redeploying.

GitHub handles the repeatable build, tests and release packaging. In the work log, record the CI run ID, public health status, test event outcomes, and elapsed redeploy time.

### Verify the host

- From your local terminal, check that `https://<host>/health` returns `200` with a trusted certificate and a public order or admin request returns `404`. Caddy exposes `GET /health` and `POST /webhooks/razorpay`.
- Open `ssh -N -L 18000:127.0.0.1:8000 <operator>@<host>`. Use `http://127.0.0.1:18000` to create a synthetic test order, repeat the exact body and idempotency key, and compare the `201` response bytes. Admin reconciliation uses the same tunnel with `X-Admin-Token`.
- In Razorpay Test Mode, point the webhook at `https://<host>/webhooks/razorpay`. Complete a test payment and record successful delivery and the order transition. On a separate test order, temporarily disable delivery, complete a test capture, and verify scheduled reconciliation repairs it after the order qualifies as stale. Re-enable delivery after this check. Keep delivery IDs, statuses and elapsed times in the work log, with no payloads or tokens.
- Time the redeploy of the reviewed artifact. Include the health and replay probes and compare with the 15-minute target. Retain the hosted CI run ID and the two Razorpay test results.

For the local rehearsal, run `bash tests/deploy_smoke.sh`. It uses isolated Compose volumes, loopback ports, Caddy's local CA, and synthetic Razorpay settings. Hosted CI, public certificate issuance, host connectivity and timing, and actual Test Mode delivery and reconciliation need the hosted run.
