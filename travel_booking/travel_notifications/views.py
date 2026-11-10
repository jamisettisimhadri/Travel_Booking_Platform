import hashlib
import hmac
import json
import logging
from datetime import datetime

from django.conf import settings
from django.http import FileResponse, Http404
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from travel_services.models import Booking
from travel_user.models import Vendor

from .models import EmailNotification
from . import razorpay_gateway
from .razorpay_gateway import RazorpayConfigError, RazorpayGatewayError
from .pdf import (
    build_booking_invoice_filename,
    build_booking_invoice_pdf,
    build_booking_pdf,
    build_booking_pdf_filename,
)
from .services import (
    notify_booking_cancelled,
    notify_booking_rescheduled,
    notify_payment_failure,
    notify_payment_success,
    notify_refund,
    retry_notification,
)

logger = logging.getLogger(__name__)


def _is_admin(user):
    role = (getattr(user, "role", "") or "").lower()
    return role in ("admin", "super_admin", "finance_admin", "operations_admin") or bool(
        getattr(user, "is_staff", False)
    )


def _is_owner_or_admin(user, booking):
    return _is_admin(user) or booking.user_id == getattr(user, "user_id", None)


def _parse_date(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    return parse_date(str(value))


def _log_payload(log):
    return {
        "email_id": log.email_id,
        "booking_id": log.booking.booking_reference if log.booking else None,
        "booking_pk": log.booking_id,
        "recipient_email": log.recipient_email,
        "subject": log.subject,
        "notification_type": log.notification_type,
        "recipient_type": log.recipient_type,
        "status": log.status,
        "error_message": log.error_message,
        "has_attachment": log.has_attachment,
        "retry_count": log.retry_count,
        "sent_at": log.sent_at.isoformat() if log.sent_at else None,
        "created_at": log.created_at.isoformat() if log.created_at else None,
        "retryable": log.is_retryable,
    }


def _payment_actor_error(request, booking):
    """Return an error response when the actor cannot pay for ``booking``."""
    if not request.user or not request.user.is_authenticated:
        return Response(
            {"message": "Sign in to complete this payment."},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if not _is_owner_or_admin(request.user, booking):
        return Response(
            {"message": "You cannot update this booking."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


def _booking_payment_payload(booking, email_status=None):
    payload = {
        "booking_id": booking.booking_id,
        "booking_reference": booking.booking_reference,
        "status": booking.status,
        "payment_status": booking.payment_status,
        "payment_reference": booking.payment_reference,
        "payment_method": booking.payment_method,
        "payment_currency": booking.payment_currency,
        "razorpay_order_id": booking.razorpay_order_id,
        "razorpay_payment_id": booking.razorpay_payment_id,
        "total_amount": str(booking.total_amount),
        "email_sent": booking.confirmation_email_sent,
    }
    if email_status is not None:
        payload["confirmation_email_status"] = email_status
    return payload


def _get_payable_booking(booking_id):
    from django.db import transaction

    with transaction.atomic():
        return Booking.objects.select_for_update().filter(pk=booking_id).first()


class BookingPaymentAPI(APIView):
    """Create a Razorpay checkout order for an unpaid booking.

    The browser opens Razorpay Checkout with ``key_id`` + ``order_id``. No
    booking is confirmed until BookingPaymentVerifyAPI verifies Razorpay's
    HMAC signature and the held seats can still be confirmed.
    """

    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["PaymentThrottle"]).PaymentThrottle]
    throttle_scope = "payment"

    def post(self, request, booking_id):
        from django.db import transaction

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(pk=booking_id).first()
            if not booking:
                raise Http404("Booking not found.")

            error = _payment_actor_error(request, booking)
            if error:
                return error
            if booking.status == "cancelled":
                return Response(
                    {"message": "This booking has been cancelled."},
                    status=status.HTTP_409_CONFLICT,
                )
            if booking.payment_status == "PAID":
                return Response(
                    {
                        "message": "Payment was already confirmed for this booking.",
                        "booking": _booking_payment_payload(booking),
                    }
                )
            if booking.payment_status == "FAILED":
                return Response(
                    {
                        "message": (
                            "Payment for this booking already failed and its seats "
                            "were released. Please choose your seats again to book."
                        ),
                        "booking": _booking_payment_payload(booking),
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            total_amount = booking.total_amount
            receipt = booking.booking_reference
            guest_name = booking.guest_name or request.user.get_full_name()
            guest_email = booking.guest_email or getattr(request.user, "email", "")
            guest_phone = booking.guest_phone or getattr(request.user, "phone_number", "")
            notes = {
                "booking_id": str(booking.booking_id),
                "booking_reference": booking.booking_reference,
            }

        try:
            order = razorpay_gateway.create_order(
                amount=total_amount, receipt=receipt, notes=notes
            )
        except RazorpayConfigError:
            logger.exception("Razorpay is not configured")
            return Response(
                {"message": "Online payment is not configured. Please try again later."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except RazorpayGatewayError as exc:
            return Response(
                {"message": str(exc) or "We could not start the payment. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        order_id = order.get("id")
        if not order_id:
            return Response(
                {"message": "We could not start the payment. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(pk=booking_id).first()
            if not booking:
                raise Http404("Booking not found.")
            error = _payment_actor_error(request, booking)
            if error:
                return error
            booking.razorpay_order_id = order_id
            booking.payment_currency = order.get("currency") or razorpay_gateway.currency()
            booking.payment_method = "razorpay"
            booking.save(update_fields=[
                "razorpay_order_id", "payment_currency", "payment_method", "updated_at",
            ])

        return Response(
            {
                "message": "Razorpay checkout ready.",
                "key_id": razorpay_gateway.key_id(),
                "order_id": order_id,
                "razorpay_order_id": order_id,
                "amount": order.get("amount"),
                "amount_subunits": order.get("amount"),
                "currency": booking.payment_currency,
                "description": f"Tripway booking {booking.booking_reference}",
                "prefill": {
                    "name": guest_name,
                    "email": guest_email,
                    "contact": guest_phone,
                },
                "booking": _booking_payment_payload(booking),
            }
        )


class BookingPaymentVerifyAPI(APIView):
    """Verify a Razorpay checkout response and confirm the booking."""

    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["PaymentThrottle"]).PaymentThrottle]
    throttle_scope = "payment"

    def post(self, request, booking_id):
        from django.db import transaction

        razorpay_order_id = (
            request.data.get("razorpay_order_id")
            or request.data.get("order_id")
            or ""
        ).strip()
        razorpay_payment_id = (
            request.data.get("razorpay_payment_id")
            or request.data.get("payment_id")
            or ""
        ).strip()
        razorpay_signature = (
            request.data.get("razorpay_signature")
            or request.data.get("signature")
            or ""
        ).strip()

        if not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
            return Response(
                {"message": "Razorpay payment details are incomplete."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(pk=booking_id).first()
            if not booking:
                raise Http404("Booking not found.")

            error = _payment_actor_error(request, booking)
            if error:
                return error

            if booking.payment_status == "PAID":
                if booking.razorpay_payment_id == razorpay_payment_id:
                    return Response(
                        {
                            "message": "Payment was already confirmed for this booking.",
                            "booking": _booking_payment_payload(booking),
                        }
                    )
                return Response(
                    {"message": "This booking has already been paid."},
                    status=status.HTTP_409_CONFLICT,
                )

            if booking.razorpay_order_id and booking.razorpay_order_id != razorpay_order_id:
                return Response(
                    {"message": "Payment order does not match this booking."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                signature_ok = razorpay_gateway.verify_payment_signature(
                    order_id=razorpay_order_id,
                    payment_id=razorpay_payment_id,
                    signature=razorpay_signature,
                )
            except RazorpayConfigError:
                logger.exception("Razorpay is not configured during verification")
                return Response(
                    {"message": "Online payment verification is unavailable."},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            if not signature_ok:
                return Response(
                    {"message": "Invalid Razorpay payment signature."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not booking.razorpay_order_id:
                booking.razorpay_order_id = razorpay_order_id

            payment = None
            try:
                payment = razorpay_gateway.fetch_payment(razorpay_payment_id)
            except RazorpayConfigError:
                payment = None
            if payment:
                payment_order_id = payment.get("order_id")
                payment_amount = payment.get("amount")
                payment_currency = payment.get("currency")
                payment_status = payment.get("status")
                if payment_order_id and payment_order_id != razorpay_order_id:
                    return Response(
                        {"message": "Payment order does not match this booking."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                expected_amount = razorpay_gateway.amount_in_subunits(booking.total_amount)
                if payment_amount is not None and int(payment_amount) != expected_amount:
                    return Response(
                        {"message": "Payment amount does not match this booking."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if payment_currency and payment_currency.upper() != razorpay_gateway.currency():
                    return Response(
                        {"message": "Payment currency does not match this booking."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if payment_status not in ("captured", "authorized"):
                    return Response(
                        {"message": "Razorpay payment is not captured."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            from travel_services.seats import (
                confirm_booking_seats,
                release_booking_seats,
            )

            seats_ok, seats_error = confirm_booking_seats(booking)
            if not seats_ok:
                # Razorpay captured the money but the seats can no longer be
                # confirmed. Refund the capture, release any held rows and
                # fail the booking so it is never shown as confirmed.
                razorpay_gateway.refund_payment(
                    razorpay_payment_id,
                    amount=booking.total_amount,
                    notes={
                        "booking_id": str(booking.booking_id),
                        "booking_reference": booking.booking_reference,
                        "reason": "seat_hold_expired",
                    },
                )
                booking.payment_status = "FAILED"
                booking.status = "pending"
                booking.payment_reference = razorpay_payment_id
                booking.payment_method = "razorpay"
                booking.payment_currency = razorpay_gateway.currency()
                booking.razorpay_order_id = razorpay_order_id
                booking.razorpay_payment_id = razorpay_payment_id
                booking.save(update_fields=[
                    "payment_status", "status", "payment_reference",
                    "payment_method", "payment_currency", "razorpay_order_id",
                    "razorpay_payment_id", "updated_at",
                ])
                release_booking_seats(booking, statuses=("held",))
                return Response(
                    {"message": seats_error, "booking": _booking_payment_payload(booking)},
                    status=status.HTTP_409_CONFLICT,
                )

            booking.payment_status = "PAID"
            booking.status = "confirmed"
            booking.payment_reference = razorpay_payment_id
            booking.payment_method = "razorpay"
            booking.payment_currency = razorpay_gateway.currency()
            booking.razorpay_order_id = razorpay_order_id
            booking.razorpay_payment_id = razorpay_payment_id
            booking.paid_at = timezone.now()
            booking.confirmed_at = timezone.now()
            booking.save(update_fields=[
                "payment_status", "status", "payment_reference",
                "payment_method", "payment_currency", "razorpay_order_id",
                "razorpay_payment_id", "paid_at", "confirmed_at", "updated_at",
            ])

        from .services import booking_email_status, notify_payment_success_async

        notify_payment_success_async(booking)
        booking.refresh_from_db(fields=["confirmation_email_sent"])
        return Response(
            {
                "message": "Payment verified. Your booking is confirmed.",
                "booking": _booking_payment_payload(
                    booking, booking_email_status(booking)
                ),
            }
        )


class BookingPaymentFailAPI(APIView):
    """Record an explicit Razorpay payment failure and release held seats."""

    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["PaymentThrottle"]).PaymentThrottle]
    throttle_scope = "payment"

    def post(self, request, booking_id):
        from django.db import transaction

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(pk=booking_id).first()
            if not booking:
                raise Http404("Booking not found.")

            error = _payment_actor_error(request, booking)
            if error:
                return error
            if booking.payment_status == "PAID":
                return Response(
                    {
                        "message": "Payment was already confirmed for this booking.",
                        "booking": _booking_payment_payload(booking),
                    }
                )

            razorpay_payment_id = (
                request.data.get("razorpay_payment_id")
                or request.data.get("payment_id")
                or ""
            ).strip()
            razorpay_order_id = (
                request.data.get("razorpay_order_id")
                or request.data.get("order_id")
                or booking.razorpay_order_id
                or ""
            ).strip()

            booking.payment_status = "FAILED"
            booking.status = "pending"
            booking.payment_reference = razorpay_payment_id or booking.payment_reference
            booking.payment_method = "razorpay"
            booking.payment_currency = razorpay_gateway.currency()
            booking.razorpay_order_id = razorpay_order_id
            if razorpay_payment_id:
                booking.razorpay_payment_id = razorpay_payment_id
            booking.save(update_fields=[
                "payment_status", "status", "payment_reference",
                "payment_method", "payment_currency", "razorpay_order_id",
                "razorpay_payment_id", "updated_at",
            ])

            from travel_services.seats import release_booking_seats

            release_booking_seats(booking, statuses=("held",))

        try:
            from .services import notify_generic_async

            notify_generic_async(booking, "failure")
        except Exception:
            logger.exception("Payment failure notification dispatch failed")

        return Response(
            {
                "message": (
                    "Payment failed. Your seats were released and no confirmation "
                    "was sent. Please choose your seats again to book."
                ),
                "booking": _booking_payment_payload(booking),
            }
        )



class BookingCancelAPI(APIView):
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["BookingCreateThrottle"]).BookingCreateThrottle]
    throttle_scope = "booking_create"

    def post(self, request, booking_id):
        from django.db import transaction

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(pk=booking_id).first()
            if not booking:
                raise Http404("Booking not found.")
            if not _is_owner_or_admin(request.user, booking):
                return Response({"message": "You cannot cancel this booking."}, status=status.HTTP_403_FORBIDDEN)
            if booking.status == "cancelled":
                return Response({"message": "This booking is already cancelled."})

            booking.status = "cancelled"
            booking.cancelled_at = timezone.now()
            booking.save(update_fields=["status", "cancelled_at", "updated_at"])
            from travel_services.seats import release_booking_seats

            release_booking_seats(booking)
            from .services import notify_generic_async

            notify_generic_async(booking, "cancelled")
        return Response(
            {
                "message": "Booking cancelled. A cancellation email has been sent.",
                "booking": {"booking_reference": booking.booking_reference, "status": booking.status},
            }
        )


class BookingRescheduleAPI(APIView):
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["BookingCreateThrottle"]).BookingCreateThrottle]
    throttle_scope = "booking_create"

    def post(self, request, booking_id):
        from django.db import transaction

        with transaction.atomic():
            booking = Booking.objects.select_for_update().filter(pk=booking_id).first()
            if not booking:
                raise Http404("Booking not found.")
            if not _is_owner_or_admin(request.user, booking):
                return Response({"message": "You cannot reschedule this booking."}, status=status.HTTP_403_FORBIDDEN)
            if booking.status == "cancelled":
                return Response({"message": "Cancelled bookings cannot be rescheduled."}, status=status.HTTP_400_BAD_REQUEST)

            travel_date = _parse_date(request.data.get("travel_date")) or _parse_date(request.data.get("check_in"))
            return_date = _parse_date(request.data.get("return_date")) or _parse_date(request.data.get("check_out"))
            if not travel_date and not return_date:
                return Response({"message": "Provide a new travel date."}, status=status.HTTP_400_BAD_REQUEST)

            if travel_date:
                booking.travel_date = travel_date
                booking.check_in = travel_date
            if return_date:
                booking.return_date = return_date
                booking.check_out = return_date
            booking.status = "confirmed"
            booking.save(update_fields=["travel_date", "check_in", "return_date", "check_out", "status", "updated_at"])
            from .services import notify_generic_async

            notify_generic_async(booking, "rescheduled")
        return Response(
            {
                "message": "Booking rescheduled. An updated confirmation email has been sent.",
                "booking": {"booking_reference": booking.booking_reference, "status": booking.status},
            }
        )


class BookingRefundAPI(APIView):
    def post(self, request, booking_id):
        if not _is_admin(request.user):
            return Response({"message": "Admin access is required."}, status=status.HTTP_403_FORBIDDEN)
        booking = Booking.objects.filter(pk=booking_id).first()
        if not booking:
            raise Http404("Booking not found.")

        stage = (request.data.get("stage") or "initiated").strip().lower()
        if stage not in ("initiated", "completed"):
            return Response({"message": "Refund stage must be initiated or completed."}, status=status.HTTP_400_BAD_REQUEST)

        if stage == "completed":
            booking.payment_status = "REFUNDED"
            booking.save()
            notify_refund(booking, initiated=False)
            message = "Refund marked complete. The customer has been notified."
        else:
            notify_refund(booking, initiated=True)
            message = "Refund initiated. The customer has been notified."

        return Response({"message": message, "booking": {"booking_reference": booking.booking_reference, "payment_status": booking.payment_status}})


class AdminEmailLogListAPI(APIView):
    def get(self, request):
        if not _is_admin(request.user):
            return Response({"message": "Admin access is required."}, status=status.HTTP_403_FORBIDDEN)

        logs = EmailNotification.objects.select_related("booking").all()
        status_filter = (request.query_params.get("status") or "").strip().upper()
        type_filter = (request.query_params.get("type") or "").strip()
        query = (request.query_params.get("q") or "").strip()

        if status_filter:
            logs = logs.filter(status=status_filter)
        if type_filter:
            logs = logs.filter(notification_type=type_filter)
        if query:
            from django.db.models import Q

            logs = logs.filter(
                Q(recipient_email__icontains=query)
                | Q(subject__icontains=query)
                | Q(booking__booking_reference__icontains=query)
            )

        stats = {
            "total": EmailNotification.objects.count(),
            "sent": EmailNotification.objects.filter(status="SENT").count(),
            "failed": EmailNotification.objects.filter(status="FAILED").count(),
            "queued": EmailNotification.objects.filter(status="QUEUED").count(),
        }
        return Response(
            {
                "logs": [_log_payload(log) for log in logs[:200]],
                "stats": stats,
                "count": logs.count(),
            }
        )


class AdminEmailLogRetryAPI(APIView):
    def post(self, request, email_id):
        if not _is_admin(request.user):
            return Response({"message": "Admin access is required."}, status=status.HTTP_403_FORBIDDEN)
        log, error = retry_notification(email_id, force=bool(request.data.get("force", True)))
        if error:
            return Response({"message": error}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"message": "Email retry completed.", "log": _log_payload(log)})


class VendorEmailLogListAPI(APIView):
    def get(self, request):
        role = (getattr(request.user, "role", "") or "").lower()
        if role != "vendor" and not _is_admin(request.user):
            return Response({"message": "Partner access is required."}, status=status.HTTP_403_FORBIDDEN)

        vendor = Vendor.objects.filter(user=request.user).first()
        if not vendor:
            vendor = Vendor.objects.filter(email__iexact=request.user.email).first()

        emails = {request.user.email.lower()} if request.user.email else set()
        if vendor:
            emails.add((vendor.email or "").lower())
            if vendor.business_email:
                emails.add(vendor.business_email.lower())
        emails.discard("")

        logs = EmailNotification.objects.select_related("booking").filter(recipient_type="partner")
        from django.db.models import Q

        ownership = Q(booking__partner__user=request.user)
        if emails:
            ownership |= Q(recipient_email__in=emails)
            ownership |= Q(booking__partner_email__in=emails)
        logs = logs.filter(ownership)

        return Response({"logs": [_log_payload(log) for log in logs[:200]], "count": logs.count()})


def booking_verify_view(request, token):
    booking = Booking.objects.filter(verification_token=token).select_related("user", "partner").first()
    context = {
        "booking": booking,
        "support_email": getattr(settings, "TRIPWAY_SUPPORT_EMAIL", "support@tripway.example"),
    }
    if not booking:
        return render(request, "booking_verify.html", context, status=404)
    return render(request, "booking_verify.html", context)


def booking_ticket_view(request, token):
    booking = Booking.objects.filter(verification_token=token).select_related("user", "partner").first()
    if not booking:
        raise Http404("Booking not found.")
    pdf_bytes = build_booking_pdf(booking)
    filename = build_booking_pdf_filename(booking)
    from io import BytesIO

    return FileResponse(
        BytesIO(pdf_bytes),
        as_attachment=True,
        filename=filename,
        content_type="application/pdf",
    )


class BookingPDFAPI(APIView):
    def get(self, request, booking_id):
        booking = Booking.objects.filter(pk=booking_id).select_related("user", "partner").first()
        if not booking:
            raise Http404("Booking not found.")
        if not _is_owner_or_admin(request.user, booking):
            return Response({"message": "You cannot download this ticket."}, status=status.HTTP_403_FORBIDDEN)
        from io import BytesIO

        return FileResponse(
            BytesIO(build_booking_pdf(booking)),
            as_attachment=True,
            filename=build_booking_pdf_filename(booking),
            content_type="application/pdf",
        )


class BookingInvoiceAPI(APIView):
    def get(self, request, booking_id):
        booking = Booking.objects.filter(pk=booking_id).select_related("user", "partner").first()
        if not booking:
            raise Http404("Booking not found.")
        if not _is_owner_or_admin(request.user, booking):
            return Response({"message": "You cannot download this invoice."}, status=status.HTTP_403_FORBIDDEN)
        from io import BytesIO

        return FileResponse(
            BytesIO(build_booking_invoice_pdf(booking)),
            as_attachment=True,
            filename=build_booking_invoice_filename(booking),
            content_type="application/pdf",
        )
