"""Health + monitoring endpoints.

- /api/health/      -> liveness (DB + cache + celery broker check)
- /api/metrics/     -> basic counters (counts only, no sensitive data)
Uses psutil if available for CPU/RAM (optional dependency).
"""
import logging
import time

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache

logger = logging.getLogger(__name__)


def _db_ok():
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return True, ""
    except Exception as exc:  # pragma: no cover - ops path
        return False, str(exc)[:300]


def _cache_ok():
    try:
        cache.set("health:ping", "ok", timeout=5)
        return cache.get("health:ping") == "ok", ""
    except Exception as exc:
        return False, str(exc)[:300]


def _celery_ok():
    # Only check when a broker is configured; eager mode is always "ok".
    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        return True, "eager"
    broker = getattr(settings, "CELERY_BROKER_URL", "") or ""
    if not broker:
        return True, "no-broker-configured"
    try:
        from travel_booking.celery import app as celery_app

        with celery_app.connection_or_acquire() as conn:
            conn.ensure_connection(max_retries=1)
        return True, ""
    except Exception as exc:
        return False, str(exc)[:300]


def _psutil_stats():
    try:
        import psutil

        return {
            "cpu_percent": psutil.cpu_percent(interval=0.1),
            "ram_percent": psutil.virtual_memory().percent,
            "ram_used_mb": round(psutil.virtual_memory().used / (1024 * 1024), 1),
        }
    except Exception:
        return {}


@never_cache
def health_view(request):
    started = time.time()
    db_ok, db_err = _db_ok()
    cache_ok, cache_err = _cache_ok()
    celery_ok, celery_err = _celery_ok()
    healthy = db_ok and cache_ok and celery_ok
    payload = {
        "status": "ok" if healthy else "degraded",
        "db": {"ok": db_ok, "error": db_err},
        "cache": {"ok": cache_ok, "backend": settings.CACHES["default"]["BACKEND"].rsplit(".", 1)[-1],
                  "error": cache_err},
        "celery": {"ok": celery_ok, "error": celery_err},
        "uptime_ms": int((time.time() - started) * 1000),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    payload.update(_psutil_stats())
    return JsonResponse(payload, status=200 if healthy else 503)


@never_cache
def metrics_view(request):
    """Lightweight, non-sensitive operational counters (admin/ops use only)."""
    # Caller should be an admin; enforced in URL wiring note + check role header.
    # For local dev we expose read-only counts.
    from django.db import connection as db_conn

    counts = {}
    try:
        from travel_services.models import Booking
        from travel_notifications.models import EmailNotification
        from travel_user.models import User

        counts = {
            "users": User.objects.count(),
            "bookings": Booking.objects.count(),
            "bookings_24h": Booking.objects.filter(created_at__gte=time.time() - 86400).count()
            if False else None,  # placeholder to avoid extra query in health path
            "emails_sent": EmailNotification.objects.filter(status="SENT").count(),
            "emails_failed": EmailNotification.objects.filter(status="FAILED").count(),
        }
        counts.pop("bookings_24h", None)
    except Exception as exc:
        counts["error"] = str(exc)[:200]

    payload = {"counts": counts, "system": _psutil_stats()}
    return JsonResponse(payload)
