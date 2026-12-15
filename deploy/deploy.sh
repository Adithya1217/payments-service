#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ( $1 != --check && $1 != --apply ) || $2 != /* || ! -r $2 ]]; then
    echo "Usage: bash deploy/deploy.sh --check|--apply /absolute/path/to/host.env" >&2
    exit 2
fi
mode=$1
env_file=$2
cd -- "$(dirname -- "$0")/.."

compose() {
    docker compose --env-file "$env_file" --project-name "${PAYMENTS_PROJECT:-payments-demo}" \
        -f compose.yaml -f compose.deploy.yaml "$@"
}

compose config --format json | python3 -c '
import json
import re
import sys
from urllib.parse import unquote, urlsplit

services = json.load(sys.stdin)["services"]
api = services["api"]["environment"]
db = services["db"]["environment"]
hostname = services["proxy"]["environment"]["CADDY_HOST"]
label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
if hostname != "localhost" and (
    len(hostname) > 253 or not re.fullmatch(rf"(?:{label}\.)+[A-Za-z]{{2,63}}", hostname)
):
    sys.exit("Set CADDY_HOST to a DNS hostname or localhost for loopback fixtures.")
if hostname == "localhost" and any(
    port.get("host_ip") != "127.0.0.1" for port in services["proxy"]["ports"]
):
    sys.exit("Localhost fixtures require PROXY_BIND=127.0.0.1.")
if not re.fullmatch(r"rzp_test_[A-Za-z0-9]+", api["RAZORPAY_KEY_ID"]):
    sys.exit("Set a Razorpay test-mode key ID.")
for key in ("RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET", "ADMIN_TOKEN"):
    if not re.fullmatch(r"[!-~]+", api[key]):
        sys.exit(f"Set a nonblank {key} without whitespace.")
try:
    dsn = urlsplit(api["DATABASE_URL"])
    database_matches = (
        dsn.scheme == "postgresql+psycopg2"
        and dsn.hostname == "db"
        and dsn.port == 5432
        and dsn.username == db["POSTGRES_USER"]
        and unquote(dsn.password or "") == db["POSTGRES_PASSWORD"]
        and dsn.path == "/" + db["POSTGRES_DB"]
        and not (dsn.query or dsn.fragment)
    )
except ValueError:
    database_matches = False
if not database_matches:
    sys.exit("DATABASE_URL must match the local Compose PostgreSQL database and credentials.")
'
echo "Deployment configuration passes."
if [[ $mode == --check ]]; then
    exit 0
fi

lock="${env_file}.deploy.lock"
if ! mkdir -- "$lock"; then
    echo "Could not acquire the deployment lock for this environment." >&2
    exit 1
fi
trap 'rmdir -- "$lock"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

compose pull db proxy
compose build api migrate
compose run --rm --no-deps proxy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
compose up -d --wait --wait-timeout 90 db
compose stop api
compose run --rm --no-deps migrate
compose up -d --no-deps --no-build --wait --wait-timeout 90 api proxy
