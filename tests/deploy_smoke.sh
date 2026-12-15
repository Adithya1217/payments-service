#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
umask 077
scratch=$(mktemp -d)
export PAYMENTS_PROJECT="payments-deploy-smoke-$$"
env_file="$scratch/host.env"

compose() {
    docker compose --env-file "$env_file" --project-name "$PAYMENTS_PROJECT" \
        -f compose.yaml -f compose.deploy.yaml "$@"
}

cleanup() {
    compose down --volumes --remove-orphans
    rm -rf -- "$scratch"
}
trap cleanup EXIT

cat > "$env_file" <<'EOF'
POSTGRES_PASSWORD=fixture-db-password
DATABASE_URL=postgresql+psycopg2://payments:fixture-db-password@db:5432/payments
RAZORPAY_KEY_ID=rzp_test_SmokeFixture
RAZORPAY_KEY_SECRET=fixture-key-secret
RAZORPAY_WEBHOOK_SECRET=fixture-webhook-secret
ADMIN_TOKEN=fixture-admin-token
CADDY_HOST=localhost
PROXY_BIND=127.0.0.1
API_PORT=0
HTTP_PORT=0
HTTPS_PORT=0
EOF

bash deploy/deploy.sh --check "$env_file"
sed 's/rzp_test_/rzp_live_/' "$env_file" > "$scratch/live.env"
if bash deploy/deploy.sh --check "$scratch/live.env" > "$scratch/rejected" 2>&1; then
    echo "Preflight accepted a live key ID." >&2
    exit 1
fi
grep -q 'Set a Razorpay test-mode key ID' "$scratch/rejected"
sed 's/^PROXY_BIND=.*/PROXY_BIND=0.0.0.0/' "$env_file" > "$scratch/public.env"
if bash deploy/deploy.sh --check "$scratch/public.env" > "$scratch/rejected" 2>&1; then
    echo "Preflight accepted a public fixture binding." >&2
    exit 1
fi
grep -q 'Localhost fixtures require PROXY_BIND' "$scratch/rejected"

probe() {
    local https_address api_address
    https_address=$(compose port proxy 443)
    api_address=
    if [[ $1 != failed-migration ]]; then
        api_address=$(compose port api 8000)
    fi
    compose cp proxy:/data/caddy/pki/authorities/local/root.crt "$scratch/caddy.crt"
    python3 - "$scratch" "${https_address##*:}" "$api_address" "$1" <<'PY'
import hashlib
import hmac
import http.client
import json
import pathlib
import ssl
import sys

scratch, https_port, api_address, phase = sys.argv[1:]
scratch = pathlib.Path(scratch)
context = ssl.create_default_context(cafile=str(scratch / "caddy.crt"))
public = http.client.HTTPSConnection("localhost", int(https_port), context=context, timeout=5)


def call(connection, method, path, status, *, body=None, headers=None):
    connection.request(method, path, body, headers or {})
    response = connection.getresponse()
    result = response.read()
    assert response.status == status, (method, path, response.status)
    return result


if phase == "failed-migration":
    call(
        public, "POST", "/webhooks/razorpay", 502, body=b"fixture-proxy-error-body",
        headers={"X-Razorpay-Signature": "fixture-proxy-error-signature"},
    )
    sys.exit(0)

private = http.client.HTTPConnection(api_address, timeout=5)
assert json.loads(call(public, "GET", "/health", 200)) == {"status": "ok", "db": "ok"}
call(public, "POST", "/orders", 404)
call(public, "GET", "/orders/fixture", 404)
call(public, "POST", "/admin/reconcile", 404, headers={"X-Admin-Token": "fixture-admin-token"})
call(public, "GET", "/webhooks/razorpay", 404)
assert json.loads(call(public, "POST", "/webhooks/razorpay", 400))["error"] == "invalid_signature"
event = b'{"event":"fixture.unknown","payload":{}}'
signature = hmac.new(b"fixture-webhook-secret", event, hashlib.sha256).hexdigest()
headers = {"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "deploy-fixture"}
assert json.loads(call(public, "POST", "/webhooks/razorpay", 200, body=event, headers=headers))[
    "status"
] == ("ignored" if phase == "first" else "duplicate")
call(private, "POST", "/admin/reconcile", 401)
call(private, "POST", "/admin/reconcile", 200, headers={"X-Admin-Token": "fixture-admin-token"})
order = call(
    private, "POST", "/orders", 201,
    body=b'{"amount_paise":100,"currency":"INR","customer_id":"deploy-fixture"}',
    headers={"Content-Type": "application/json", "Idempotency-Key": "deploy-fixture"},
)
saved = scratch / "order.json"
if phase == "first":
    saved.write_bytes(order)
else:
    assert order == saved.read_bytes()
PY
}

bash deploy/deploy.sh --apply "$env_file"
probe first
compose exec -T api alembic check
compose exec -T db psql -U payments -d payments -v ON_ERROR_STOP=1 \
    -c "UPDATE alembic_version SET version_num = 'fixture_missing_revision'"
if bash deploy/deploy.sh --apply "$env_file" > "$scratch/migration-output" 2>&1; then
    echo "Deployment passed with a missing migration revision." >&2
    exit 1
fi
grep -q 'fixture_missing_revision' "$scratch/migration-output"
if [[ -n $(compose ps --status running --quiet api) ]]; then
    echo "API is running after a failed migration." >&2
    exit 1
fi
probe failed-migration
compose logs --no-color proxy > "$scratch/proxy-logs"
grep -q '"status":502' "$scratch/proxy-logs"
if grep -q 'fixture-proxy-error-' "$scratch/proxy-logs"; then
    echo "Proxy error logs included a webhook fixture marker." >&2
    exit 1
fi
compose exec -T db psql -U payments -d payments -v ON_ERROR_STOP=1 \
    -c "UPDATE alembic_version SET version_num = '0001'"
echo "Migration failure kept the API stopped, and the proxy logged a redacted 502."
time bash deploy/deploy.sh --apply "$env_file"
probe redeploy
echo "Deployment smoke passed, including HTTPS route isolation and durable replay after redeploy."
