"""Email notification orchestration for Tripway bookings.

Design notes
------------
* Every attempt is written to ``EmailNotification`` before the SMTP call, so a
  failure can never roll back a successful booking.
* ``dedupe_key`` is unique per booking/type/recipient. A SENT row means the
  email is never sent twice; a FAILED row can be retried from admin.
* PDF generation and SMTP errors are isolated from the booking transaction.
"""
import json
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import strip_tags

from travel_services.models import Booking

from .models import EmailNotification
from .pdf import build_booking_pdf, build_booking_pdf_filename

logger = logging.getLogger(__name__)

SUBJECTS = {
    "booking_pending": "Your Tripway booking is pending — {ref}",
    "booking_confirmed": "Your Tripway Booking is Confirmed! – Booking ID: {ref}",
    "payment_successful": "Payment received — {ref}",
    "payment_failed": "Payment could not be completed — {ref}",
    "booking_cancelled": "Booking cancelled — {ref}",
    "booking_rescheduled": "Booking rescheduled — {ref}",
    "refund_initiated": "Refund initiated — {ref}",
    "refund_completed": "Refund completed — {ref}",
    "trip_reminder": "Your Tripway trip is coming up — {ref}",
    "partner_new_booking": "New Tripway booking for your service — {ref}",
    "admin_new_booking": "New booking on Tripway — {ref}",
    "booking_verification": "Verify Tripway booking — {ref}",
}

TEMPLATE_MAP = {
    "booking_pending": "emails/booking_pending.html",
    "booking_confirmed": "emails/booking_confirmed.html",
    "payment_successful": "emails/payment_successful.html",
    "payment_failed": "emails/payment_failed.html",
    "booking_cancelled": "emails/booking_cancelled.html",
    "booking_rescheduled": "emails/booking_rescheduled.html",
    "refund_initiated": "emails/refund_initiated.html",
    "refund_completed": "emails/refund_completed.html",
    "trip_reminder": "emails/trip_reminder.html",
    "partner_new_booking": "emails/partner_new_booking.html",
    "admin_new_booking": "emails/admin_new_booking.html",
    "booking_verification": "emails/booking_confirmed.html",
}

PDF_TYPES = {"booking_confirmed", "payment_successful"}


def is_live_email_delivery_configured():
    """Return whether this process is configured to hand mail to an SMTP relay.

    Django's console backend is valuable locally, but a successful ``send()``
    there only means the message was printed to stdout—not that a traveller
    received it. Callers use this distinction when reporting delivery status
    to the booking UI.
    """
    backend = getattr(settings, "EMAIL_BACKEND", "")
    return bool(
        getattr(settings, "EMAIL_HOST", "").strip()
        and backend == "django.core.mail.backends.smtp.EmailBackend"
    )


def booking_email_status(booking, notification_type="booking_confirmed"):
    """Return a UI-safe status for the latest customer notification.

    ``sent`` means the configured SMTP server accepted the message. It does
    not claim mailbox delivery, which SMTP cannot guarantee synchronously.
    """
    if not is_live_email_delivery_configured():
        return "not_configured"

    log = (
        EmailNotification.objects.filter(
            booking=booking,
            notification_type=notification_type,
            recipient_type="customer",
        )
        .order_by("-updated_at")
        .first()
    )
    if not log:
        return "queued"
    if log.status == "SENT":
        return "sent"
    if log.status == "FAILED":
        return "failed"
    return "queued"


def _support():
    return {
        "support_email": getattr(settings, "TRIPWAY_SUPPORT_EMAIL", "support@tripway.example"),
        "support_phone": getattr(settings, "TRIPWAY_SUPPORT_PHONE", "+1 (800) 412-TREK"),
        "site_url": getattr(settings, "SITE_URL", "http://127.0.0.1:8000").rstrip("/"),
    }


def _money(value):
    try:
        return "$" + f"{Decimal(str(value or 0)):,.2f}"
    except Exception:
        return "$0.00"


def _date(value):
    if not value:
        return "—"
    try:
        return value.strftime("%d %b %Y")
    except Exception:
        return str(value)


def booking_display_dates(booking):
    service = booking.service_type or booking.item_type
    start = booking.travel_date or booking.check_in
    end = booking.return_date or booking.check_out
    if service in ("stay", "car_rental", "bike_rental", "multi_city") and start and end:
        return f"{_date(start)} – {_date(end)}"
    return _date(start)


def _passengers(booking):
    raw = (booking.passenger_details or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(item) for item in data][:10]
    except (TypeError, ValueError):
        pass
    return [line.strip() for line in raw.splitlines() if line.strip()][:10]


def build_context(booking, notification_type, recipient_type, recipient_email, extra=None):
    ctx = _support()
    ctx.update(
        {
            "booking": booking,
            "notification_type": notification_type,
            "recipient_type": recipient_type,
            "recipient_email": recipient_email,
            "customer_name": booking.guest_name
            or f"{booking.user.first_name} {booking.user.last_name}".strip()
            or "Traveller",
            "booking_reference": booking.booking_reference,
            "service_label": booking.service_label,
            "destination": booking.destination or booking.location or "—",
            "display_dates": booking_display_dates(booking),
            "passengers": _passengers(booking),
            "subtotal_display": _money(booking.subtotal or booking.total_amount),
            "taxes_display": _money(booking.taxes),
            "fees_display": _money(booking.fees),
            "total_display": _money(booking.total_amount),
            "refund_amount_display": _money(
                booking.refund_amount
                if booking.refund_amount is not None
                else booking.total_amount
            ),
            "paid_at_display": _date(booking.paid_at) if booking.paid_at else "—",
            "verification_url": f"{ctx['site_url']}/booking/verify/{booking.verification_token}/",
            "ticket_url": f"{ctx['site_url']}/booking/ticket/{booking.verification_token}/",
            "logo_url": f"{ctx['site_url']}/static/image/tripway-logo.png",
            "year": timezone.now().year,
        }
    )
    if extra:
        ctx.update(extra)
    return ctx


def _recipient_for(booking, recipient_type):
    if recipient_type == "customer":
        return (booking.guest_email or booking.user.email or "").strip()
    if recipient_type == "partner":
        if booking.partner_email:
            return booking.partner_email.strip()
        if booking.partner and booking.partner.user:
            return (booking.partner.user.email or "").strip()
        return ""
    if recipient_type == "admin":
        configured = getattr(settings, "BOOKING_ADMIN_EMAIL", "").strip()
        if configured:
            return configured
        from travel_user.models import User

        admin = (
            User.objects.filter(
                role__in=(
                    "admin",
                    "super_admin",
                    "finance_admin",
                    "operations_admin",
                    "support_admin",
                )
            )
            .exclude(email="")
            .order_by("user_id")
            .first()
        )
        return (admin.email if admin else getattr(settings, "DEFAULT_FROM_EMAIL", "")).strip()
    return ""


def _dedupe_key(booking, notification_type, recipient_email):
    return f"booking:{booking.booking_id}:{notification_type}:{recipient_email.lower()}"


def _build_pdf(booking):
    try:
        return build_booking_pdf(booking), build_booking_pdf_filename(booking)
    except Exception as exc:  # PDF failure must not block the email itself
        logger.exception("Booking PDF generation failed for %s", booking.booking_reference)
        return None, None


def send_notification(
    booking,
    notification_type,
    recipient_type="customer",
    recipient_email=None,
    force=False,
    extra_context=None,
):
    """Send one email and return the ``EmailNotification`` row."""
    if notification_type not in SUBJECTS:
        raise ValueError(f"Unknown notification type: {notification_type}")

    recipient_email = (recipient_email or _recipient_for(booking, recipient_type) or "").strip()
    key = _dedupe_key(booking, notification_type, recipient_email or f"no-recipient-{recipient_type}")

    existing = EmailNotification.objects.filter(dedupe_key=key).first()
    if existing and existing.status == "SENT" and not force:
        return existing

    log = existing or EmailNotification(
        booking=booking,
        notification_type=notification_type,
        recipient_type=recipient_type,
        recipient_email=recipient_email,
        dedupe_key=key,
        subject="",
    )
    log.booking = booking
    log.notification_type = notification_type
    log.recipient_type = recipient_type
    log.recipient_email = recipient_email
    log.subject = SUBJECTS[notification_type].format(ref=booking.booking_reference)
    log.status = "QUEUED"
    log.error_message = ""
    log.has_attachment = notification_type in PDF_TYPES
    log.last_attempt_at = timezone.now()
    log.save()

    if not recipient_email:
        log.mark_failed(f"No {recipient_type} email address is available for this booking.")
        return log

    try:
        validate_email(recipient_email)
    except ValidationError:
        log.mark_failed(f"Invalid recipient email address: {recipient_email}")
        return log

    try:
        context = build_context(booking, notification_type, recipient_type, recipient_email, extra_context)
        html_body = render_to_string(TEMPLATE_MAP[notification_type], context)
        text_body = strip_tags(html_body)
        message = EmailMultiAlternatives(
            subject=log.subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[recipient_email],
        )
        message.attach_alternative(html_body, "text/html")

        if notification_type in PDF_TYPES:
            pdf_bytes, pdf_name = _build_pdf(booking)
            if pdf_bytes:
                message.attach(pdf_name, pdf_bytes, "application/pdf")
            else:
                log.has_attachment = False

        message.send()
        log.mark_sent()
        if notification_type == "booking_confirmed" and recipient_type == "customer":
            Booking.objects.filter(pk=booking.pk).update(confirmation_email_sent=True)
        if notification_type == "booking_pending" and recipient_type == "customer":
            Booking.objects.filter(pk=booking.pk).update(pending_email_sent=True)
    except Exception as exc:
        logger.exception("Email delivery failed: %s → %s", notification_type, recipient_email)
        log.mark_failed(str(exc))
    return log


def retry_notification(email_id, force=True):
    log = EmailNotification.objects.filter(pk=email_id).select_related("booking").first()
    if not log:
        return None, "Notification not found."
    if not log.booking:
        return log, "This notification is no longer linked to a booking."
    if log.status == "SENT" and not force:
        return log, "This email was already delivered."
    updated = send_notification(
        log.booking,
        log.notification_type,
        recipient_type=log.recipient_type,
        recipient_email=log.recipient_email,
        force=force,
    )
    return updated, None


def notify_new_booking(booking):
    """Send the pending/confirmed set plus partner and admin alerts."""
    if booking.payment_status == "PAID":
        send_notification(booking, "payment_successful")
        send_notification(booking, "booking_confirmed")
    else:
        send_notification(booking, "booking_pending")

    send_notification(booking, "partner_new_booking", recipient_type="partner")
    send_notification(booking, "admin_new_booking", recipient_type="admin")


# ---------------------------------------------------------------------------
# Async dispatch helpers (Celery). Always called via transaction.on_commit
# so the booking row is durable before the task fires. If Celery is in
# eager mode this is equivalent to a direct call.
# ---------------------------------------------------------------------------
def _dispatch(task_func, *args, **kwargs):
    try:
        from django.db import transaction

        result = transaction.on_commit(lambda: task_func.delay(*args, **kwargs))
        return result
    except Exception:
        logger.exception("Celery dispatch failed, falling back to inline")
        # Fallback: run inline so dev without broker still sends mail.
        try:
            return task_func.run(*args, **kwargs)
        except Exception:
            logger.exception("Inline fallback also failed")


def notify_new_booking_async(booking):
    from .tasks import notify_new_booking_task

    return _dispatch(notify_new_booking_task, booking.pk)


def notify_payment_success_async(booking):
    from .tasks import notify_payment_success_task

    return _dispatch(notify_payment_success_task, booking.pk)


def notify_generic_async(booking, kind, **kwargs):
    from .tasks import notify_generic_task

    return _dispatch(notify_generic_task, booking.pk, kind, **kwargs)


def notify_payment_success(booking):
    # One customer confirmation is sufficient after payment. Sending both a
    # payment receipt and a booking confirmation created duplicate messages.
    send_notification(booking, "booking_confirmed")


def notify_payment_failure(booking):
    send_notification(booking, "payment_failed")
    # A pending email is useful, but never a confirmation while unpaid.
    send_notification(booking, "booking_pending")


def notify_booking_cancelled(booking):
    send_notification(booking, "booking_cancelled")
    if booking.partner_email or booking.partner:
        send_notification(booking, "booking_cancelled", recipient_type="partner")


def notify_booking_rescheduled(booking):
    send_notification(booking, "booking_rescheduled")
    if booking.partner_email or booking.partner:
        send_notification(booking, "booking_rescheduled", recipient_type="partner")


def notify_refund(booking, initiated=True):
    if initiated:
        send_notification(booking, "refund_initiated")
    else:
        send_notification(booking, "refund_completed")


def send_trip_reminders(days_before=3):
    """Send one reminder per eligible confirmed booking."""
    target = timezone.localdate() + timedelta(days=days_before)
    sent = 0
    bookings = Booking.objects.filter(
        status="confirmed",
        payment_status="PAID",
        reminder_sent_at__isnull=True,
    ).filter(Q(travel_date=target) | Q(travel_date__isnull=True, check_in=target))
    for booking in bookings:
        log = send_notification(booking, "trip_reminder")
        if log and log.status == "SENT":
            booking.reminder_sent_at = timezone.now()
            booking.save(update_fields=["reminder_sent_at", "updated_at"])
            sent += 1
    return sent
