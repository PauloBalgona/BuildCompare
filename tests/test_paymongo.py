import base64
import json
from decimal import Decimal

from app.services import paymongo
from app.services.paymongo import (
    create_payment_intent,
    retrieve_payment_intent,
)


class _FakeResponse:
    def __init__(self, value):
        self.body = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.body[:size]


def test_create_payment_intent_uses_server_credentials_and_centavos(monkeypatch):
    seen = {}
    response = {
        "data": {
            "id": "pi_test_payment_123",
            "attributes": {
                "client_key": "pi_test_payment_123_secret_test",
                "status": "awaiting_payment_method",
                "livemode": False,
            },
        }
    }

    def fake_urlopen(request, timeout):
        seen["request"] = request
        seen["timeout"] = timeout
        return _FakeResponse(response)

    monkeypatch.setattr(paymongo, "urlopen", fake_urlopen)
    intent = create_payment_intent(
        "sk_test_private",
        order_id="BC-ORDER-123",
        amount=Decimal("20.50"),
        payment_method_types=("card", "gcash"),
        timeout=9,
    )

    request = seen["request"]
    payload = json.loads(request.data)
    expected_auth = base64.b64encode(b"sk_test_private:").decode()
    assert request.full_url == "https://api.paymongo.com/v1/payment_intents"
    assert request.get_header("Authorization") == f"Basic {expected_auth}"
    assert payload["data"]["attributes"]["amount"] == 2050
    assert payload["data"]["attributes"]["payment_method_allowed"] == [
        "card",
        "gcash",
    ]
    assert payload["data"]["attributes"]["currency"] == "PHP"
    assert seen["timeout"] == 9
    assert intent == {
        "id": "pi_test_payment_123",
        "client_key": "pi_test_payment_123_secret_test",
        "livemode": False,
    }


def test_retrieve_payment_intent_uses_server_credentials(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["request"] = request
        return _FakeResponse(
            {
                "data": {
                    "id": "pi_test_payment_123",
                    "attributes": {
                        "status": "succeeded",
                        "amount": 2050,
                        "currency": "PHP",
                        "livemode": False,
                    },
                }
            }
        )

    monkeypatch.setattr(paymongo, "urlopen", fake_urlopen)
    intent = retrieve_payment_intent("sk_test_private", "pi_test_payment_123")
    request = seen["request"]
    expected_auth = base64.b64encode(b"sk_test_private:").decode()
    assert request.full_url == (
        "https://api.paymongo.com/v1/payment_intents/pi_test_payment_123"
    )
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == f"Basic {expected_auth}"
    assert intent["status"] == "succeeded"
    assert intent["amount"] == 2050


def test_create_payment_intent_accepts_a_cart_reference(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen["payload"] = json.loads(request.data)
        return _FakeResponse(
            {
                "data": {
                    "id": "pi_test_cart_123",
                    "attributes": {
                        "client_key": "pi_test_cart_123_secret_test",
                        "status": "awaiting_payment_method",
                        "livemode": False,
                    },
                }
            }
        )

    monkeypatch.setattr(paymongo, "urlopen", fake_urlopen)
    create_payment_intent(
        "sk_test_private",
        cart_id=42,
        amount=Decimal("20.50"),
        payment_method_types=("card", "gcash"),
    )

    assert (
        seen["payload"]["data"]["attributes"]["description"]
        == "BuildCompare cart 42"
    )
