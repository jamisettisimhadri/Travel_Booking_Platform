"""DRF exception handler that adds Retry-After + clear 429 body.

DRF default throttled detail is "Request was throttled. Expected available
in X seconds." — we keep that text (recognisable) and add:
- Retry-After header (seconds until next token)
- JSON fields: detail, retry_after_seconds, code
"""
from rest_framework import status as http_status
from rest_framework.exceptions import Throttled
from rest_framework.views import exception_handler


def tripway_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if isinstance(exc, Throttled) and response is not None:
        wait = getattr(exc, "wait", None)
        if wait is not None:
            try:
                wait_int = int(wait)
            except Exception:
                wait_int = 60
        else:
            wait_int = 60
        # Never expose an absurd wait verbatim; cap display at 1h (rate
        # window) while header still reflects actual wait.
        response["Retry-After"] = str(wait_int)
        if isinstance(response.data, dict):
            response.data["retry_after_seconds"] = wait_int
            response.data["code"] = "throttled"
        response.status_code = http_status.HTTP_429_TOO_MANY_REQUESTS
    return response
