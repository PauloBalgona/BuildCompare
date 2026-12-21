import base64
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

PAYMONGO_API_BASE_URL = "https://api.paymongo.com"
PAYMONGO_SESSION_ID_PATTERN = re.compile(r"^cs_[A-Za-z0-9_-]{6,100}$")
PAYMONGO_PAYMENT_INTENT_ID_PATTERN = re.compile(r"^pi_[A-Za-z0-9_-]{6,100}$")
PAYMONGO_PAYMENT_ID_PATTERN = re.compile(r"^pay_[A-Za-z0-9_-]{6,100}$")
PAYMONGO_REFUND_ID_PATTERN = re.compile(r"^re_[A-Za-z0-9_-]{6,100}$")


class PayMongoError(RuntimeError):
    pass


def _request(path, secret_key, *, payload=None, method="POST", timeout=15):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    credentials = base64.b64encode(f"{secret_key}:".encode()).decode("ascii")
    request = Request(
        f"{PAYMONGO_API_BASE_URL}{path}",
        data=body,
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            response_body = response.read(1_048_577)
    except HTTPError as exc:
        exc.close()
        raise PayMongoError(
            f"PayMongo rejected the request (HTTP {exc.code})."
        ) from exc
    except (TimeoutError, URLError, OSError) as exc:
        raise PayMongoError("PayMongo could not be reached. Try again shortly.") from exc

    if len(response_body) > 1_048_576:
        raise PayMongoError("PayMongo returned an unexpectedly large response.")
    try:
        result = json.loads(response_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PayMongoError("PayMongo returned an invalid response.") from exc
    if not isinstance(result, dict):
        raise PayMongoError("PayMongo returned an invalid response.")
    return result


def _amount_in_centavos(amount):
    try:
        amount_minor = int(
            (Decimal(amount) * 100).quantize(
                Decimal(1),
                rounding=ROUND_HALF_UP,
            )
        )
    except (ArithmeticError, TypeError, ValueError) as exc:
        raise PayMongoError("The order total is invalid for PayMongo.") from exc
    if amount_minor <= 0:
        raise PayMongoError("PayMongo requires a positive payment amount.")
    return amount_minor


def create_payment_intent(
    secret_key,
    *,
    order_id=None,
    cart_id=None,
    amount,
    payment_method_types,
    timeout=15,
):
    if bool(order_id) == bool(cart_id):
        raise PayMongoError("Provide exactly one order or cart reference.")
    if not payment_method_types:
        raise PayMongoError("No PayMongo payment methods are configured.")
    amount_minor = _amount_in_centavos(amount)
    if amount_minor < 100:
        raise PayMongoError("PayMongo requires a minimum payment of PHP 1.00.")
    result = _request(
        "/v1/payment_intents",
        secret_key,
        payload={
            "data": {
                "attributes": {
                    "amount": amount_minor,
                    "currency": "PHP",
                    "payment_method_allowed": list(payment_method_types),
                    "description": (
                        f"BuildCompare order {order_id}"
                        if order_id
                        else f"BuildCompare cart {cart_id}"
                    ),
                }
            }
        },
        timeout=timeout,
    )
    intent = result.get("data")
    attributes = intent.get("attributes") if isinstance(intent, dict) else None
    intent_id = intent.get("id") if isinstance(intent, dict) else None
    client_key = attributes.get("client_key") if isinstance(attributes, dict) else None
    if (
        not isinstance(intent_id, str)
        or not PAYMONGO_PAYMENT_INTENT_ID_PATTERN.fullmatch(intent_id)
        or not isinstance(client_key, str)
        or not client_key
        or len(client_key) > 255
        or attributes.get("status") != "awaiting_payment_method"
        or not isinstance(attributes.get("livemode"), bool)
    ):
        raise PayMongoError("PayMongo returned an invalid Payment Intent.")
    return {
        "id": intent_id,
        "client_key": client_key,
        "livemode": attributes["livemode"],
    }


def retrieve_payment_intent(secret_key, intent_id, *, timeout=15):
    if (
        not isinstance(intent_id, str)
        or not PAYMONGO_PAYMENT_INTENT_ID_PATTERN.fullmatch(intent_id)
    ):
        raise PayMongoError("The PayMongo Payment Intent ID is invalid.")
    result = _request(
        f"/v1/payment_intents/{quote(intent_id, safe='')}",
        secret_key,
        method="GET",
        timeout=timeout,
    )
    intent = result.get("data")
    attributes = intent.get("attributes") if isinstance(intent, dict) else None
    if (
        not isinstance(intent, dict)
        or intent.get("id") != intent_id
        or not isinstance(attributes, dict)
        or not isinstance(attributes.get("status"), str)
    ):
        raise PayMongoError("PayMongo returned an invalid Payment Intent.")
    return {"id": intent_id, **attributes}


def expire_checkout_session(secret_key, session_id, *, timeout=15):
    if (
        not isinstance(session_id, str)
        or not PAYMONGO_SESSION_ID_PATTERN.fullmatch(session_id)
    ):
        raise PayMongoError("The PayMongo Checkout Session ID is invalid.")
    return _request(
        f"/v1/checkout_sessions/{quote(session_id, safe='')}/expire",
        secret_key,
        payload={},
        timeout=timeout,
    )


def create_refund(secret_key, *, payment_id, amount, timeout=15):
    if (
        not isinstance(payment_id, str)
        or not PAYMONGO_PAYMENT_ID_PATTERN.fullmatch(payment_id)
    ):
        raise PayMongoError("The PayMongo payment ID is invalid.")
    amount_minor = _amount_in_centavos(amount)
    result = _request(
        "/v1/refunds",
        secret_key,
        payload={
            "data": {
                "attributes": {
                    "amount": amount_minor,
                    "payment_id": payment_id,
                    "reason": "requested_by_customer",
                }
            }
        },
        timeout=timeout,
    )
    refund = result.get("data")
    attributes = refund.get("attributes") if isinstance(refund, dict) else None
    refund_id = refund.get("id") if isinstance(refund, dict) else None
    if (
        not isinstance(refund_id, str)
        or not PAYMONGO_REFUND_ID_PATTERN.fullmatch(refund_id)
        or not isinstance(attributes, dict)
        or attributes.get("payment_id") != payment_id
        or attributes.get("amount") != amount_minor
        or attributes.get("currency", "PHP").upper() != "PHP"
        or attributes.get("status") not in {"pending", "succeeded", "failed"}
        or not isinstance(attributes.get("livemode"), bool)
    ):
        raise PayMongoError("PayMongo returned an invalid refund.")
    return {"id": refund_id, **attributes}


def retrieve_refund(secret_key, refund_id, *, timeout=15):
    if (
        not isinstance(refund_id, str)
        or not PAYMONGO_REFUND_ID_PATTERN.fullmatch(refund_id)
    ):
        raise PayMongoError("The PayMongo refund ID is invalid.")
    result = _request(
        f"/v1/refunds/{quote(refund_id, safe='')}",
        secret_key,
        method="GET",
        timeout=timeout,
    )
    refund = result.get("data")
    attributes = refund.get("attributes") if isinstance(refund, dict) else None
    if (
        not isinstance(refund, dict)
        or refund.get("id") != refund_id
        or not isinstance(attributes, dict)
        or not isinstance(attributes.get("payment_id"), str)
        or not isinstance(attributes.get("amount"), int)
        or attributes.get("status") not in {"pending", "succeeded", "failed"}
        or not isinstance(attributes.get("livemode"), bool)
    ):
        raise PayMongoError("PayMongo returned an invalid refund.")
    return {"id": refund_id, **attributes}
