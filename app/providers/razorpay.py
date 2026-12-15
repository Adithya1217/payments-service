import re
from typing import Protocol, runtime_checkable

import httpx

from app.config import Settings

ORDERS_URL = "https://api.razorpay.com/v1/orders"
DEFINITE_REJECTIONS = {
    "authentication failed",
    "the amount must be at least inr 1.00",
    "amount: must be no less than 0",
    "the amount must be an integer",
    "amount exceeds maximum amount allowed",
    "currency: validation_failure: bad_request_invalid_currency",
    "receipt: the length must be no more than 40",
    "receipt: validation_failure: bad_request_encoding_validation_failed",
}


class ProviderOrderRejected(Exception):
    """The provider definitely rejected creation."""


class ProviderOutcomeUnknown(Exception):
    """An order may exist at the provider."""


class OrderProvider(Protocol):
    def create_order(
        self, *, amount_paise: int, currency: str, receipt: str
    ) -> str: ...


@runtime_checkable
class ReconciliationProvider(OrderProvider, Protocol):
    def list_orders(
        self, *, receipt: str, start: int, end: int, count: int, skip: int
    ) -> list[dict]: ...

    def fetch_order(self, order_id: str) -> dict: ...

    def list_payments(self, order_id: str) -> list[dict]: ...


def valid_order_id(value: object) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch(r"order_[A-Za-z0-9]{1,64}", value)
    )


class RazorpayOrderProvider:
    def __init__(
        self, settings: Settings, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        if not settings.razorpay_key_id or not settings.razorpay_key_secret:
            raise ValueError("Razorpay test credentials are required")
        self._auth = httpx.BasicAuth(
            settings.razorpay_key_id.get_secret_value(),
            settings.razorpay_key_secret.get_secret_value(),
        )
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(
            auth=self._auth,
            timeout=5.0,
            trust_env=False,
            follow_redirects=False,
            transport=self._transport,
        )

    def _fetch(self, url: str, **params: str | int) -> dict:
        try:
            with self._client() as client:
                response = client.get(url, params=params)
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError):
            raise ProviderOutcomeUnknown from None
        if not isinstance(data, dict):
            raise ProviderOutcomeUnknown
        return data

    def _collection(self, url: str, **params: str | int) -> list[dict]:
        data = self._fetch(url, **params)
        items = data.get("items")
        if (
            data.get("entity") != "collection"
            or not isinstance(items, list)
            or type(data.get("count")) is not int
            or data["count"] != len(items)
            or any(not isinstance(item, dict) for item in items)
        ):
            raise ProviderOutcomeUnknown
        return items

    def list_orders(
        self, *, receipt: str, start: int, end: int, count: int, skip: int
    ) -> list[dict]:
        return self._collection(
            ORDERS_URL,
            receipt=receipt,
            count=count,
            skip=skip,
            **{"from": start, "to": end},
        )

    def fetch_order(self, order_id: str) -> dict:
        if not valid_order_id(order_id):
            raise ProviderOutcomeUnknown
        return self._fetch(f"{ORDERS_URL}/{order_id}")

    def list_payments(self, order_id: str) -> list[dict]:
        if not valid_order_id(order_id):
            raise ProviderOutcomeUnknown
        return self._collection(f"{ORDERS_URL}/{order_id}/payments")

    def create_order(self, *, amount_paise: int, currency: str, receipt: str) -> str:
        try:
            with self._client() as client:
                response = client.post(
                    ORDERS_URL,
                    json={
                        "amount": amount_paise,
                        "currency": currency,
                        "receipt": receipt,
                    },
                )
        except httpx.RequestError:
            raise ProviderOutcomeUnknown from None

        if response.status_code in (401, 403):
            raise ProviderOrderRejected
        try:
            data = response.json()
        except ValueError:
            raise ProviderOutcomeUnknown from None
        if not isinstance(data, dict):
            raise ProviderOutcomeUnknown
        if response.status_code == 400:
            error = data.get("error")
            if isinstance(error, dict):
                description = error.get("description")
                if (
                    isinstance(description, str)
                    and description.strip().casefold().rstrip(".")
                    in DEFINITE_REJECTIONS
                ):
                    raise ProviderOrderRejected

        order_id = data.get("id")
        if (
            not response.is_success
            or data.get("entity") != "order"
            or not valid_order_id(order_id)
            or type(data.get("amount")) is not int
            or data["amount"] != amount_paise
            or data.get("currency") != currency
            or data.get("receipt") != receipt
        ):
            raise ProviderOutcomeUnknown
        return order_id
