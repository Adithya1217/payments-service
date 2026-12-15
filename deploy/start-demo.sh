#!/bin/sh
set -eu

port=${PORT:-10000}
runtime_dir=$(mktemp -d /tmp/payments-demo.XXXXXX)
db_dir="$runtime_dir/db"
socket_dir="$runtime_dir/socket"
api_pid=

cleanup() {
    trap '' TERM INT
    if [ -n "$api_pid" ]; then
        kill -TERM "$api_pid" 2>/dev/null || true
        wait "$api_pid" 2>/dev/null || true
    fi
    if [ -f "$db_dir/postmaster.pid" ]; then
        pg_ctl -D "$db_dir" -m fast -w stop
    fi
    rm -rf -- "$runtime_dir"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

mkdir -m 700 "$socket_dir"
initdb -D "$db_dir" --username=demo --auth-local=peer --auth-host=reject \
    --no-locale --encoding=UTF8 --no-instructions
pg_ctl -D "$db_dir" -w start -o "-c listen_addresses='' \
    -c unix_socket_directories=$socket_dir -c unix_socket_permissions=0700 \
    -c shared_buffers=16MB -c max_connections=15"

# The query host overrides the URL host and passes the socket directory to libpq.
export DATABASE_URL="postgresql+psycopg2://demo@localhost/payments?host=$socket_dir"
unset RAZORPAY_KEY_ID RAZORPAY_KEY_SECRET RAZORPAY_WEBHOOK_SECRET ADMIN_TOKEN \
    RECONCILIATION_ENABLED
createdb --host="$socket_dir" --username=demo payments
alembic upgrade head

uvicorn app.demo.server:app --host 0.0.0.0 --port "$port" --workers 1 --no-access-log &
api_pid=$!
wait "$api_pid"
