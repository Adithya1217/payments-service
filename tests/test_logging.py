import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from app.models.payment import IdempotencyKey, Order
from app.services import orders

pytestmark = pytest.mark.anyio


async def test_unhandled_error_returns_and_logs_safe_correlated_trace(
    client, monkeypatch, capsys
):
    order_id = uuid4()
    request_id = str(uuid4())
    private_detail = "private-provider-response"
    private_header = "private-authorization-value"

    def fail_order_read(*_args):
        raise RuntimeError(private_detail)

    monkeypatch.setattr(orders, "get_order", fail_order_read)
    # The transport propagates escaped app errors by default, like an ASGI server.
    response = await client.get(
        f"/orders/{order_id}",
        headers={"X-Request-ID": request_id, "Authorization": private_header},
    )

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == request_id
    assert response.json() == {"error": "internal_error", "request_id": request_id}
    logs = capsys.readouterr().out
    assert private_detail not in logs + response.text
    assert private_header not in logs + response.text
    entries = [json.loads(line) for line in logs.splitlines()]
    assert len(entries) == 2
    for entry in entries:
        assert entry["request_id"] == request_id
        assert entry["order_id"] == str(order_id)
    error = next(entry for entry in entries if entry["level"] == "error")
    assert error["error_type"] == "RuntimeError"
    assert any(frame["function"] == "fail_order_read" for frame in error["trace"])
    assert all(set(frame) == {"file", "line", "function"} for frame in error["trace"])


@pytest.mark.parametrize(
    "request_ids",
    [["private-invalid-id"], [str(uuid4()), str(uuid4())], ["a" * 200]],
)
async def test_invalid_request_ids_are_replaced(client, capsys, request_ids):
    response = await client.get(
        "/health", headers=[("X-Request-ID", value) for value in request_ids]
    )
    assert response.status_code == 200
    request_id = response.headers["X-Request-ID"]
    assert str(UUID(request_id)) == request_id
    logs = capsys.readouterr().out
    assert all(value not in logs + request_id for value in request_ids)
    assert json.loads(logs)["request_id"] == request_id


async def test_order_logs_correlate_create_replay_and_read(app, client, capsys):
    key = str(uuid4())
    payload = {"amount_paise": 1299, "currency": "INR", "customer_id": key}
    try:
        created = await client.post(
            "/orders", headers={"Idempotency-Key": key}, json=payload
        )
        replay = await client.post(
            "/orders", headers={"Idempotency-Key": key}, json=payload
        )
        order_id = created.json()["id"]
        read = await client.get(f"/orders/{order_id}")
        health = await client.get("/health")

        assert (created.status_code, replay.status_code, read.status_code) == (
            201,
            201,
            200,
        )
        assert replay.content == created.content
        entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        by_id = {entry["request_id"]: entry for entry in entries}
        for response in (created, replay, read):
            assert by_id[response.headers["X-Request-ID"]]["order_id"] == order_id
        assert "order_id" not in by_id[health.headers["X-Request-ID"]]
    finally:
        with app.state.db_engine.begin() as db:
            db.execute(delete(IdempotencyKey).where(IdempotencyKey.key == key))
            db.execute(delete(Order).where(Order.customer_id == key))
