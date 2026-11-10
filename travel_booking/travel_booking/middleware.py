"""Request timing + slow-query logging middleware."""
import logging
import time

from django.conf import settings

logger = logging.getLogger("travel_booking")


class CacheHeadersMiddleware:
    """Browser caching: immutable profile photos, no-store for profile API.

    Profile photos are content-addressed by filename (new path after each
    upload), so they can be cached long-term with immutable. The JSON
    profile API is personal and must never be cached by the browser.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith("/media/profile_photos/") and response.status_code == 200:
            response["Cache-Control"] = "public, max-age=86400, immutable"
        if request.path == "/api/profile/" and request.method == "GET":
            response["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response["Pragma"] = "no-cache"
        return response


class RequestTimingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.slow_ms = getattr(settings, "SLOW_QUERY_MS", 500)

    def __call__(self, request):
        started = time.time()
        response = self.get_response(request)
        elapsed_ms = (time.time() - started) * 1000
        response["X-Response-Time-ms"] = f"{elapsed_ms:.1f}"
        # Surface throttle state to clients + ops.
        if response.status_code == 429:
            logger.warning(
                "Throttled API request: %s %s ip=%s user=%s retry_after=%s",
                request.method, request.path,
                request.META.get("REMOTE_ADDR", "-"),
                getattr(getattr(request, "user", None), "email", "anon"),
                response.get("Retry-After", "-"),
            )
        if elapsed_ms >= self.slow_ms and request.path.startswith("/api/"):
            logger.warning(
                "Slow API request: %s %s took %.1fms (status %s)",
                request.method, request.path, elapsed_ms, response.status_code,
            )
        return response
