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
