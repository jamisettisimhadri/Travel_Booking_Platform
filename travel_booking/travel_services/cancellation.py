"""Cancellation eligibility, policy parsing and refund estimation.

The booking stores a snapshot of the applicable cancellation policy as free
text (copied from the listing/vendor terms). This module parses the common
"free cancellation up to X hours/days" and "N% refund" phrases so the refund
quote is driven by that policy instead of being hard-coded in the views.

Nothing here talks to Razorpay: it only decides whether a booking can be
cancelled and how much of the paid amount is refundable. The cancellation API
revalidates the quote inside a locked transaction before moving any money.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.utils import timezone

DEFAULT_FREE_CANCELLATION_HOURS = 48
DEFAULT_REFUND_PERCENT = 100
TWOPLACES = Decimal("0.01")

# Bookings in these states can still be cancelled by the traveller.
CANCELLABLE_STATUSES = ("pending", "confirmed", "rescheduled")
# A refund attempt in either state must never be repeated automatically.
REFUND_LOCKED_STATUSES = ("pending", "processed")


def money(value) -> Decimal:
    """Quantise a value to 2 decimal places using commercial rounding."""
    return Decimal(str(value or "0")).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def parse_policy_terms(policy_text) -> tuple[int, int]:
    """Return ``(free_cancellation_hours, refund_percent)`` for a policy.

    Defaults mirror the Booking model's default policy (free cancellation up
    to 48 hours, full refund). Explicit percentages in the vendor's terms —
    for example "50% refund" — are honoured.
    """
    text = str(policy_text or "")

    hours = DEFAULT_FREE_CANCELLATION_HOURS
    match = re.search(r"(\d+)\s*(?:hours?|hrs?)\b", text, re.IGNORECASE)
    if match:
        hours = max(0, min(int(match.group(1)), 24 * 30))
    else:
        match = re.search(r"(\d+)\s*days?\b", text, re.IGNORECASE)
        if match:
            hours = max(0, min(int(match.group(1)) * 24, 24 * 30))

    percent = DEFAULT_REFUND_PERCENT
    match = re.search(r"(\d{1,3})\s*%", text, re.IGNORECASE)
    if match:
        value = int(match.group(1))
        if 0 <= value <= 100:
            percent = value

    return hours, percent


def booking_start_date(booking):
    return booking.travel_date or booking.check_in


def _start_datetime(booking):
    start = booking_start_date(booking)
    if not start:
        return None
    naive = datetime.combine(start, time.min)
    if timezone.is_naive(naive):
        return timezone.make_aware(naive, timezone.get_current_timezone())
    return naive


def has_valid_payment(booking) -> bool:
    """True only for a paid booking with a genuine Razorpay payment id."""
    payment_id = str(booking.razorpay_payment_id or "").strip()
    return booking.payment_status == "PAID" and payment_id.startswith("pay_")


def cancellation_quote(booking, now=None) -> dict:
    """Return the server-authoritative cancellation quote for ``booking``.

    ``refund_amount`` is an estimate shown in the confirmation modal; the
    cancellation endpoint recalculates it before calling Razorpay.
    """
    now = now or timezone.now()
    hours, percent = parse_policy_terms(booking.cancellation_policy)
    start = _start_datetime(booking)
    deadline = start - timedelta(hours=hours) if start else None
    paid = booking.payment_status == "PAID"
    valid_payment = has_valid_payment(booking)

    quote = {
        "cancellable": False,
        "reason": "",
        "policy": booking.cancellation_policy or "",
        "free_cancellation_hours": hours,
        "free_cancellation_deadline": deadline.isoformat() if deadline else None,
        "refund_percentage": 0,
        "refund_amount": money(0),
        "refund_available": valid_payment,
        "payment_status": booking.payment_status,
        "status": booking.status,
        "refund_status": booking.refund_status or "none",
    }

    if booking.status == "cancelled":
        quote["reason"] = "This booking is already cancelled."
        return quote
    if booking.status == "completed":
        quote["reason"] = "Completed trips cannot be cancelled."
        return quote
    if booking.status not in CANCELLABLE_STATUSES:
        quote["reason"] = "This booking can no longer be cancelled."
        return quote
    if booking.refund_status in REFUND_LOCKED_STATUSES or booking.refund_id:
        quote["reason"] = "A refund for this booking has already been requested."
        return quote
    if booking.payment_status in ("REFUNDED", "PARTIALLY_REFUNDED"):
        quote["reason"] = "This booking has already been refunded."
        return quote

    start_date = booking_start_date(booking)
    if start_date and start_date < timezone.localdate(now):
        quote["reason"] = "This trip has already started."
        return quote

    quote["cancellable"] = True

    if not paid:
        # Nothing was captured, so cancellation is free and no refund runs.
        quote["refund_percentage"] = 0
        quote["refund_amount"] = money(0)
        quote["refund_available"] = False
        return quote

    if not valid_payment:
        # Paid, but without a genuine Razorpay payment id we must never call
        # the refund API. Support reconciles this booking manually.
        quote["refund_percentage"] = 0
        quote["refund_amount"] = money(0)
        quote["refund_available"] = False
        return quote

    if deadline is None or now <= deadline:
        quote["refund_percentage"] = percent
        quote["refund_amount"] = money(
            Decimal(str(booking.total_amount or 0)) * Decimal(percent) / Decimal(100)
        )
    else:
        # Inside the free-cancellation window the booking is still
        # cancellable, but the stored policy makes it non-refundable.
        quote["refund_percentage"] = 0
        quote["refund_amount"] = money(0)

    return quote
