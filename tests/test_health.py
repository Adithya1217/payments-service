import json
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.anyio


async def test_health(client, capsys):
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}
    request_id = response.headers["X-Request-ID"]
    assert str(UUID(request_id)) == request_id
    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    [request_log] = [entry for entry in entries if entry["event"] == "http_request"]
    assert request_log["request_id"] == request_id
    assert request_log["route"] == "/health"
    assert request_log["status_code"] == 200


async def test_health_returns_503_on_database_error(app, client, monkeypatch, capsys):
    def cannot_connect():
        raise OperationalError(None, None, RuntimeError("private database error"))

    monkeypatch.setattr(app.state.db_engine, "connect", cannot_connect)
    response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "db": "error"}
    logs = capsys.readouterr().out
    assert "private database error" not in logs
    entries = [json.loads(line) for line in logs.splitlines()]
    assert [entry["event"] for entry in entries] == [
        "database_health_failed",
        "http_request",
    ]
    assert all(
        entry["request_id"] == response.headers["X-Request-ID"] for entry in entries
    )
