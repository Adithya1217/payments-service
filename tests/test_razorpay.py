import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.providers.razorpay import (
    ProviderOrderRejected,
    ProviderOutcomeUnknown,
    RazorpayOrderProvider,
)

PAYLOAD = {"amount": 999, "currency": "INR", "receipt": f"rcpt_{uuid4().hex}"}
ORDER = {"id": "order_Test123", "entity": "order", **PAYLOAD}
DUMMY_SECRET = "synthetic-secret"


def provider_with_handler(handler):
    settings = Settings(
        database_url="postgresql://localhost/test",
        razorpay_key_id="rzp_test_Dummy",
        razorpay_key_secret=DUMMY_SECRET,
        _env_file=None,
    )
    return RazorpayOrderProvider(settings, transport=httpx.MockTransport(handler))


def create(provider):
    return provider.create_order(
        amount_paise=PAYLOAD["amount"],
        currency=PAYLOAD["currency"],
        receipt=PAYLOAD["receipt"],
    )


def test_adapter_sends_expected_order_request():
    def handler(request):
        assert request.url == "https://api.razorpay.com/v1/orders"
        assert request.method == "POST"
        assert request.headers["authorization"].startswith("Basic ")
        assert json.loads(request.content) == PAYLOAD
        return httpx.Response(200, json=ORDER)

    assert create(provider_with_handler(handler)) == ORDER["id"]


@pytest.mark.parametrize(
    ("status", "data"),
    [
        (401, {}),
        (400, {"error": {"description": "Amount exceeds maximum amount allowed."}}),
    ],
)
def test_adapter_maps_definite_rejections(status, data):
    provider = provider_with_handler(lambda _request: httpx.Response(status, json=data))
    with pytest.raises(ProviderOrderRejected):
        create(provider)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            400,
            json={
                "error": {
                    "description": "Duplicate request. This request has already been processed."
                }
            },
        ),
        httpx.Response(
            400,
            json={
                "error": {
                    "description": "Request failed because another order operation is in progress."
                }
            },
        ),
        httpx.Response(400, json={"error": {"description": "Unrecognized rejection"}}),
        httpx.Response(429),
        httpx.Response(500),
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json=[ORDER]),
        httpx.Response(200, json={**ORDER, "receipt": "different"}),
        httpx.Response(200, json={**ORDER, "amount": str(PAYLOAD["amount"])}),
        httpx.Response(200, json={**ORDER, "currency": "USD"}),
        httpx.Response(200, json={**ORDER, "id": "payment_Test123"}),
        httpx.Response(307, headers={"Location": "https://example.invalid"}),
    ],
)
def test_adapter_preserves_uncertain_outcomes_without_retry(response):
    requests = []

    def handler(request):
        requests.append(request)
        return response

    with pytest.raises(ProviderOutcomeUnknown):
        create(provider_with_handler(handler))
    assert len(requests) == 1


def test_adapter_does_not_retry_a_network_timeout():
    requests = []

    def timeout(request):
        requests.append(request)
        raise httpx.ReadTimeout("private transport detail", request=request)

    with pytest.raises(ProviderOutcomeUnknown, match="^$"):
        create(provider_with_handler(timeout))
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("key_id", "secret"),
    [("rzp_live_Dummy", DUMMY_SECRET), ("rzp_test_Dummy", ""), ("", DUMMY_SECRET)],
)
def test_settings_reject_live_or_partial_credentials(key_id, secret):
    with pytest.raises(ValidationError, match="complete test-mode key pair") as exc:
        Settings(
            database_url="postgresql://localhost/test",
            razorpay_key_id=key_id,
            razorpay_key_secret=secret,
            _env_file=None,
        )
    assert DUMMY_SECRET not in str(exc.value)


def test_blank_settings_leave_provider_disabled():
    settings = Settings(
        database_url="postgresql://localhost/test",
        razorpay_key_id="",
        razorpay_key_secret="",
        _env_file=None,
    )
    assert settings.razorpay_key_id is None
    assert settings.razorpay_key_secret is None


def test_reconciliation_adapter_paginates_receipt_search_only():
    paths = []
    payments = [{"id": f"pay_{index}"} for index in range(101)]

    def handler(request):
        assert request.method == "GET"
        paths.append(request.url.path)
        if request.url.path.endswith("/payments"):
            assert not request.url.params
            return httpx.Response(
                200,
                json={
                    "entity": "collection",
                    "count": len(payments),
                    "items": payments,
                },
            )
        elif request.url.path.endswith(ORDER["id"]):
            return httpx.Response(200, json=ORDER)
        else:
            assert dict(request.url.params) == {
                "receipt": PAYLOAD["receipt"],
                "from": "100",
                "to": "400",
                "count": "100",
                "skip": "0",
            }
        return httpx.Response(
            200, json={"entity": "collection", "count": 0, "items": []}
        )

    provider = provider_with_handler(handler)
    assert (
        provider.list_orders(
            receipt=PAYLOAD["receipt"], start=100, end=400, count=100, skip=0
        )
        == []
    )
    assert provider.fetch_order(ORDER["id"]) == ORDER
    assert provider.list_payments(ORDER["id"]) == payments
    assert paths == [
        "/v1/orders",
        f"/v1/orders/{ORDER['id']}",
        f"/v1/orders/{ORDER['id']}/payments",
    ]


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (429, {"entity": "collection", "count": 0, "items": []}),
        (200, {"entity": "collection", "count": 1, "items": []}),
        (200, {"entity": "collection", "count": 1, "items": ["invalid"]}),
    ],
)
def test_reconciliation_adapter_rejects_incomplete_collection(status, payload):
    provider = provider_with_handler(
        lambda _request: httpx.Response(status, json=payload)
    )
    with pytest.raises(ProviderOutcomeUnknown):
        provider.list_orders(
            receipt=PAYLOAD["receipt"], start=100, end=400, count=100, skip=0
        )
