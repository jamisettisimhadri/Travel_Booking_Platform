"""Small Razorpay gateway wrapper used by the booking payment endpoints.

Only the pieces the booking flow needs live here: order creation, signature
verification and converting a booking total into Razorpay's smallest currency
unit. The client is created lazily so a missing key never breaks Django boot.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings

logger = logging.getLogger(__name__)


class RazorpayConfigError(RuntimeError):
    """Raised when Razorpay credentials are missing from settings."""


class RazorpayGatewayError(RuntimeError):
    """Raised when Razorpay rejects an order or payment request."""


def key_id() -> str:
    value = (getattr(settings, "RAZORPAY_KEY_ID", "") or "").strip()
    if not value:
        raise RazorpayConfigError("RAZORPAY_KEY_ID is not configured.")
    return value


def key_secret() -> str:
    value = (getattr(settings, "RAZORPAY_KEY_SECRET", "") or "").strip()
    if not value:
        raise RazorpayConfigError("RAZORPAY_KEY_SECRET is not configured.")
    return value


def currency() -> str:
    return (getattr(settings, "RAZORPAY_CURRENCY", "INR") or "INR").strip().upper()


def amount_in_subunits(amount) -> int:
    """Return ``amount`` in paise/cents as an integer."""
    value = (Decimal(str(amount or "0")) * 100).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return int(value)


def get_client():
    """Create a Razorpay client using the configured API keys."""
    import razorpay

    return razorpay.Client(auth=(key_id(), key_secret()))


def create_order(*, amount, receipt, notes=None) -> dict:
    """Create a Razorpay order and return its response payload."""
    payload = {
        "amount": amount_in_subunits(amount),
        "currency": currency(),
        "receipt": (receipt or "")[:40],
        "notes": notes or {},
    }
    if payload["amount"] < 100:
        raise RazorpayGatewayError(
            "The booking total is too small to charge through Razorpay."
        )
    try:
        return get_client().order.create(data=payload)
    except RazorpayConfigError:
        raise
    except Exception as exc:  # razorpay raises its own error subclasses
        logger.warning("Razorpay order creation failed: %s", exc)
        raise RazorpayGatewayError(
            "We could not start the payment. Please try again."
        ) from exc


def fetch_order(order_id: str) -> dict | None:
    """Fetch an order, returning ``None`` when it can no longer be reused."""
    try:
        return get_client().order.fetch(order_id)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.info("Could not fetch Razorpay order %s: %s", order_id, exc)
        return None


def fetch_payment(payment_id: str) -> dict | None:
    """Fetch payment details for audit/method enrichment."""
    try:
        return get_client().payment.fetch(payment_id)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.info("Could not fetch Razorpay payment %s: %s", payment_id, exc)
        return None


def verify_payment_signature(
    *, order_id: str, payment_id: str, signature: str
) -> bool:
    """Verify Razorpay's HMAC signature for a checkout response."""
    expected = hmac.new(
        key_secret().encode(),
        f"{order_id}|{payment_id}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def refund_payment(payment_id: str, *, amount=None, notes=None) -> dict | None:
    """Refund a captured Razorpay payment.

    Used when payment succeeded at Razorpay but the seat hold can no longer be
    confirmed. Returning ``None`` keeps the failure visible in logs without
    blocking the booking response.
    """
    payload = {"notes": notes or {}}
    if amount is not None:
        payload["amount"] = amount_in_subunits(amount)
    try:
        return get_client().payment.refund(payment_id, data=payload)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.exception("Razorpay refund failed for %s: %s", payment_id, exc)
        return None


def create_refund(payment_id: str, *, amount, notes=None) -> dict:
    """Create a Razorpay refund and raise on any failure.

    Unlike :func:`refund_payment` this does not swallow errors: the
    cancellation endpoint must know whether Razorpay accepted the refund so it
    never marks a refund as processed without confirmation.
    """
    payment_id = str(payment_id or "").strip()
    if not payment_id.startswith("pay_"):
        raise RazorpayGatewayError(
            "A valid Razorpay payment reference is required to refund this booking."
        )
    payload = {
        "amount": amount_in_subunits(amount),
        "notes": notes or {},
    }
    if payload["amount"] <= 0:
        raise RazorpayGatewayError("The refund amount must be greater than zero.")
    try:
        return get_client().payment.refund(payment_id, data=payload)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.warning("Razorpay refund request failed for %s: %s", payment_id, exc)
        raise RazorpayGatewayError(
            "Razorpay could not process the refund. Please try again or contact support."
        ) from exc


# ---------------------------------------------------------------------------
# Saved cards (Customers + TokenHQ)
# ---------------------------------------------------------------------------

# Razorpay card networks -> PaymentMethod.BRANDS values.
NETWORK_BRANDS = {
    "visa": "visa",
    "mastercard": "mastercard",
    "master card": "mastercard",
    "american express": "amex",
    "amex": "amex",
    "rupay": "rupay",
    "maestro": "maestro",
    "diners club": "diners",
    "diners": "diners",
    "jcb": "jcb",
    "union pay": "unionpay",
    "unionpay": "unionpay",
}


def brand_from_network(network) -> str:
    """Map a Razorpay ``card.network`` value to a stored brand slug."""
    value = (str(network or "")).strip().lower()
    return NETWORK_BRANDS.get(value, "other")


def normalize_contact(value) -> str:
    """Return a Razorpay-safe contact number or an empty string.

    Razorpay accepts 8–15 digits including the country code. Indian numbers
    stored without a country code are prefixed with ``+91``.
    """
    raw = "".join(ch for ch in str(value or "") if ch.isdigit() or ch == "+")
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    digits = raw.lstrip("+")
    if not raw.startswith("+") and len(digits) == 10:
        raw = "+91" + digits
    if not raw.startswith("+"):
        raw = "+" + raw
    digits = raw.lstrip("+")
    if len(digits) < 8:
        return ""
    return ("+" + digits)[:15]


def is_provider_token(value) -> bool:
    """True only for genuine Razorpay token ids (never legacy fake tokens)."""
    return str(value or "").strip().startswith("token_")


def create_customer(*, name=None, email=None, contact=None, notes=None) -> dict:
    """Create (or fetch, with ``fail_existing=0``) a Razorpay customer.

    Razorpay requires ``customer_id`` in Standard Checkout to show previously
    saved cards. ``fail_existing=0`` makes this idempotent for retries.
    """
    payload = {"fail_existing": "0"}
    if name:
        payload["name"] = str(name)[:50]
    if email:
        payload["email"] = str(email)[:64]
    contact = normalize_contact(contact)
    if contact:
        payload["contact"] = contact
    if notes:
        payload["notes"] = notes
    try:
        return get_client().customer.create(data=payload)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.warning("Razorpay customer creation failed: %s", exc)
        raise RazorpayGatewayError(
            "We could not prepare saved cards for this account."
        ) from exc


def fetch_customer(customer_id: str) -> dict | None:
    """Fetch a Razorpay customer, or ``None`` when it is unavailable."""
    try:
        return get_client().customer.fetch(customer_id)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.info("Could not fetch Razorpay customer %s: %s", customer_id, exc)
        return None


def list_customer_tokens(customer_id: str) -> list | None:
    """Return the customer's saved-card tokens, or ``None`` if unsupported.

    ``GET /customers/{id}/tokens`` is part of the saved-cards/TokenHQ feature.
    When the merchant account does not have it enabled (or the network fails)
    we return ``None`` so callers keep using locally stored metadata.
    """
    if not customer_id:
        return None
    try:
        result = get_client().token.all(customer_id)
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.info("Could not list tokens for Razorpay customer %s: %s", customer_id, exc)
        return None
    if isinstance(result, dict):
        items = result.get("items") or result.get("tokens") or []
        return items if isinstance(items, list) else []
    return result if isinstance(result, list) else []


def fetch_token(token_id: str) -> dict | None:
    """Fetch card properties for a genuine token, or ``None`` if unavailable."""
    if not is_provider_token(token_id):
        return None
    try:
        return get_client().token.fetchToken(data={"id": token_id})
    except RazorpayConfigError:
        raise
    except Exception as exc:
        logger.info("Could not fetch Razorpay token %s: %s", token_id, exc)
        return None


def delete_token(token_id: str, *, customer_id: str | None = None) -> bool:
    """Delete a saved card token at Razorpay.

    Returns ``True`` when the provider confirmed deletion (or the token no
    longer exists). Raises ``RazorpayGatewayError`` on failures that should be
    surfaced to the user, so the caller can keep local state consistent.
    """
    if not is_provider_token(token_id):
        # Legacy local-only token: nothing exists at Razorpay to remove.
        return True
    try:
        client = get_client()
    except RazorpayConfigError:
        raise
    try:
        client.token.deleteToken(data={"id": token_id})
        return True
    except Exception as exc:
        message = str(exc).lower()
        if "not found" in message or "does not exist" in message or "invalid token" in message:
            return True
        logger.info("Razorpay token delete failed for %s: %s", token_id, exc)
    # Older TokenHQ accounts expose deletion under the customer resource.
    if customer_id:
        try:
            client.token.delete(customer_id, token_id)
            return True
        except Exception as exc:
            logger.info(
                "Razorpay customer token delete failed for %s/%s: %s",
                customer_id, token_id, exc,
            )
    raise RazorpayGatewayError(
        "Razorpay could not remove this saved card. Please try again."
    )


def card_token_from_payment(payment: dict | None) -> dict | None:
    """Extract genuine token/card metadata from a Razorpay payment entity."""
    if not payment or payment.get("method") != "card":
        return None
    token_id = str(payment.get("token_id") or "").strip()
    card = payment.get("card") or {}
    details = {
        "token_id": token_id,
        "card_id": str(payment.get("card_id") or card.get("id") or "").strip(),
        "last4": str(card.get("last4") or "").strip(),
        "network": card.get("network") or "",
        "brand": brand_from_network(card.get("network")),
        "card_type": card.get("type") or "",
        "issuer": card.get("issuer") or "",
        "name": str(card.get("name") or "").strip(),
    }
    for key in ("expiry_month", "expiry_year"):
        value = card.get(key)
        if value in (None, ""):
            continue
        try:
            details[key] = int(value)
        except (TypeError, ValueError):
            pass
    return details
