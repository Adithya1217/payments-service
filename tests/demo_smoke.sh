#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

image=payments-portfolio-smoke
container=$(mktemp -d)
container_name=${container##*/}
rmdir "$container"
trap 'docker rm -f "$container_name" >/dev/null 2>&1 || true' EXIT

docker build -f Dockerfile.demo -t "$image" .
docker run -d --name "$container_name" -e PORT=17841 --memory=512m \
    -p 127.0.0.1::17841 "$image" >/dev/null
address=$(docker port "$container_name" 17841/tcp)

if ! python3 - "$address" <<'PY'
import http.client
import json
import sys
import time
from uuid import UUID

address = sys.argv[1]


def call(method, path, expected_status):
    with_connection = http.client.HTTPConnection(address, timeout=3)
    try:
        with_connection.request(method, path)
        response = with_connection.getresponse()
        body = response.read()
        assert response.status == expected_status, (method, path, response.status)
        return body
    finally:
        with_connection.close()


for attempt in range(60):
    try:
        assert json.loads(call("GET", "/health", 200)) == {"status": "ok", "db": "ok"}
        break
    except (OSError, http.client.HTTPException):
        if attempt == 59:
            raise
        time.sleep(1)

assert b"Payment lifecycle demo" in call("GET", "/", 200)
assert b"loadScenario" in call("GET", "/demo/demo.js", 200)
assert b".workspace" in call("GET", "/demo/style.css", 200)

snapshot = call("GET", "/demo/scenario", 200)
result = json.loads(snapshot)
created, replay = result["create"], result["replay"]
order_id = str(UUID(created["response"]["id"]))
assert created["status_code"] == replay["status_code"] == 201
assert json.dumps(created["response"]) == json.dumps(replay["response"])
assert created["response"]["status"] == "PENDING"
assert created["response"]["amount_paise"] == 24900
assert replay["byte_identical"] is True and replay["persisted_orders"] == 1
assert result["link"]["response"]["status"] == "AWAITING_PAYMENT"
assert result["capture"] == {
    "event": "payment.captured",
    "event_status": "processed",
    "payment_status": "CAPTURED",
    "order_status": "PAID",
    "order_id": order_id,
}

for method, path in (
    ("POST", "/orders"),
    ("GET", f"/orders/{order_id}"),
    ("POST", f"/orders/{order_id}/pay"),
    ("POST", f"/orders/{order_id}/cancel"),
    ("POST", "/admin/reconcile"),
    ("POST", "/webhooks/razorpay"),
    ("GET", "/openapi.json"),
):
    call(method, path, 404)

call("POST", "/demo/scenario", 405)
assert call("GET", "/demo/scenario", 200) == snapshot
print("Demo smoke passed: explicit PORT, healthy PostgreSQL, assets, replay, capture, and public route isolation.")
PY
then
    docker logs "$container_name"
    exit 1
fi

docker exec "$container_name" sh -eu -c '
    set -- /tmp/payments-demo.*/socket
    database_state=$(psql -h "$1" -d payments -Atqc "
        SELECT current_setting('\''listen_addresses'\'') = '\'''\'',
               (SELECT version_num FROM alembic_version),
               (SELECT count(*) FROM orders),
               (SELECT status FROM provider_payments);
    ")
    test "$database_state" = "t|0001|1|CAPTURED"
'
echo "PostgreSQL socket check passed: TCP disabled, migration at 0001, one order, one captured payment."
docker stop -t 10 "$container_name" >/dev/null
test "$(docker inspect --format '{{.State.ExitCode}}' "$container_name")" = 143
echo "Demo container shut down within 10 seconds."
