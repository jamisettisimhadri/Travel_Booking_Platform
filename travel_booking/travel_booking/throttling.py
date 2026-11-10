"""DRF rate-limit throttles for Tripway.

Design (fixes the reported "Request was throttled. Expected available in
3319 seconds." — DRF, not Nginx/middleware/external API):

ROOT CAUSE (verified by reproduction):
- SearchAPI used AnonRateThrottle (scope `search` 120/hour, keyed by IP)
  + BookingListCreateAPI used UserRateThrottle (scope `booking` 30/hour)
  for BOTH GET list and POST create + ProfileAPI used 120/hour for
  GET and PATCH. On 127.0.0.1 all local users share one IP bucket,
  and the frontend's syncProfile loop + 180ms search debounce burned
  through those tight buckets in minutes.

FIX (endpoint-specific, not blanket increases):
- Read-only, cached/public data (search, booking list, profile GET, ticket
  GET) gets a generous scoped rate keyed by user-if-auth else IP
  (ScopedRateThrottle). Authenticated users no longer starve each other
  via shared IP.
- Writes that cost money / can be abused (login/register/OTP/reset,
  booking create, payment POST, profile PATCH, cancel/reschedule) keep
  strict low limits.
- Method-aware throttles split GET vs POST on the same endpoint.
- Throttled responses include Retry-After (see exceptions.py handler);
  throttled attempts are logged for abuse detection (see middleware.py).

Rates are env-tunable via DEFAULT_THROTTLE_RATES in settings.py.
"""
import logging

from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle, UserRateThrottle

logger = logging.getLogger("travel_booking.throttling")


def _log_throttle(request, scope):
    user = getattr(request, "user", None)
    ident = getattr(user, "email", "") or getattr(user, "user_id", "") or "anon"
    logger.warning(
        "Throttled: scope=%s %s %s user=%s ip=%s",
        scope, request.method, request.path, ident,
        request.META.get("REMOTE_ADDR", "-"),
    )


class AuthThrottle(AnonRateThrottle):
    """Strict brute-force protection for login/register/OTP/password-reset.
    Keep strict per requirements; keyed by IP (unauthenticated)."""
    scope = "auth"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


class SearchThrottle(ScopedRateThrottle):
    """Public search (cached, read-only). ScopedRateThrottle keys by user
    when authenticated, else by IP — one heavy user no longer blocks all
    on the same NAT. Rate set in settings (default 600/hour)."""
    scope = "search"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


class BookingListThrottle(ScopedRateThrottle):
    """GET /api/bookings/ (read-only list). Generous — browsing My Bookings
    must not hit the strict create limit."""
    scope = "booking_list"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


class BookingCreateThrottle(UserRateThrottle):
    """POST /api/bookings/ (create). Strict — prevents duplicate/abuse
    booking floods. Scope `booking_create`."""
    scope = "booking_create"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


class PaymentThrottle(UserRateThrottle):
    """POST Razorpay payment order/verification. Strict — never confirm without
    a verified Razorpay signature; protects against double-charge loops."""
    scope = "payment"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


class ProfileReadThrottle(ScopedRateThrottle):
    scope = "profile_read"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


class ProfileWriteThrottle(UserRateThrottle):
    scope = "profile_write"

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if not allowed:
            _log_throttle(request, self.scope)
        return allowed


# Backwards-compat aliases (old imports)
BookingThrottle = BookingCreateThrottle
ProfileThrottle = ProfileWriteThrottle
