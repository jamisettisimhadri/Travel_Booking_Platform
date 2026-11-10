"""Celery background tasks for Tripway notifications.

All tasks are idempotent (dedupe_key in EmailNotification) and safe to
retry. Booking success NEVER depends on email delivery.
"""
import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    max_retries=5,
    default_retry_delay=60,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    name="travel_notifications.send_single_notification",
)
def send_single_notification_task(self, booking_id, notification_type, recipient_type="customer", recipient_email=None, force=False):
    """Send one email for a booking (idempotent via dedupe_key)."""
    from travel_services.models import Booking
    from .services import send_notification

    booking = Booking.objects.filter(pk=booking_id).first()
    if not booking:
        logger.warning("Task: booking %s not found, skipping %s", booking_id, notification_type)
        return None
    try:
        log = send_notification(
            booking,
            notification_type,
            recipient_type=recipient_type,
            recipient_email=recipient_email,
            force=force,
        )
        return log.email_id if log else None
    except Exception as exc:
        logger.exception("send_single_notification failed: %s", exc)
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    retry_backoff=True,
    name="travel_notifications.notify_new_booking_async",
)
def notify_new_booking_task(self, booking_id):
    """Async version of notify_new_booking (after commit)."""
    from travel_services.models import Booking
    from .services import notify_new_booking

    booking = Booking.objects.filter(pk=booking_id).first()
    if not booking:
        return None
    notify_new_booking(booking)
    return booking.booking_reference


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    name="travel_notifications.notify_payment_success_async",
)
def notify_payment_success_task(self, booking_id):
    from travel_services.models import Booking
    from .services import notify_payment_success

    booking = Booking.objects.filter(pk=booking_id).first()
    if not booking:
        return None
    notify_payment_success(booking)
    return booking.booking_reference


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    name="travel_notifications.notify_generic_async",
)
def notify_generic_task(self, booking_id, kind, **kwargs):
    """Generic dispatcher: kind in cancelled/rescheduled/refund/failure."""
    from travel_services.models import Booking
    from .services import (
        notify_booking_cancelled,
        notify_booking_rescheduled,
        notify_payment_failure,
        notify_refund,
    )

    booking = Booking.objects.filter(pk=booking_id).first()
    if not booking:
        return None
    if kind == "cancelled":
        notify_booking_cancelled(booking)
    elif kind == "rescheduled":
        notify_booking_rescheduled(booking)
    elif kind == "refund":
        notify_refund(booking, initiated=kwargs.get("initiated", True))
    elif kind == "failure":
        notify_payment_failure(booking)
    return booking.booking_reference


@shared_task(bind=True, name="travel_notifications.send_trip_reminders")
def send_trip_reminders_task(self):
    """Periodic task: send trip reminders (schedule via celery beat)."""
    from .services import send_trip_reminders

    return send_trip_reminders(days_before=3)


@shared_task(bind=True, max_retries=3, name="travel_notifications.retry_failed_emails_task")
def retry_failed_emails_task(self, limit=50):
    """Retry FAILED emails (bounded) — suitable for beat schedule."""
    from .models import EmailNotification
    from .services import retry_notification

    failed = EmailNotification.objects.filter(status="FAILED", retry_count__lt=5).order_by("created_at")[:limit]
    retried = 0
    for log in failed:
        try:
            updated, err = retry_notification(log.email_id, force=True)
            if updated:
                retried += 1
        except Exception:
            logger.exception("Retry failed for email %s", log.email_id)
    return retried


@shared_task(bind=True, name="travel_notifications.expire_pending_bookings")
def expire_pending_bookings_task(self):
    """Expire unpaid bookings older than BOOKING_EXPIRE_MINUTES."""
    from django.conf import settings
    from django.utils import timezone
    from datetime import timedelta

    from travel_services.models import Booking

    minutes = getattr(settings, "BOOKING_EXPIRE_MINUTES", 30)
    cutoff = timezone.now() - timedelta(minutes=minutes)
    expired = Booking.objects.filter(
        status="pending", payment_status="PENDING", created_at__lt=cutoff
    ).update(status="cancelled")
    return expired
