from django.db import models
from django.utils import timezone


class EmailNotification(models.Model):
    """Audit log for every booking-related email Tripway attempts to send."""

    NOTIFICATION_TYPES = (
        ("booking_pending", "Booking Pending"),
        ("booking_confirmed", "Booking Confirmed"),
        ("payment_successful", "Payment Successful"),
        ("payment_failed", "Payment Failed"),
        ("booking_cancelled", "Booking Cancelled"),
        ("booking_rescheduled", "Booking Rescheduled"),
        ("refund_initiated", "Refund Initiated"),
        ("refund_completed", "Refund Completed"),
        ("trip_reminder", "Upcoming Trip Reminder"),
        ("partner_new_booking", "Partner — New Booking"),
        ("admin_new_booking", "Admin — New Booking"),
        ("booking_verification", "Booking Verification"),
    )

    RECIPIENT_TYPES = (
        ("customer", "Customer"),
        ("partner", "Partner"),
        ("admin", "Admin"),
    )

    STATUS_CHOICES = (
        ("QUEUED", "Queued"),
        ("SENT", "Sent"),
        ("FAILED", "Failed"),
        ("SKIPPED", "Skipped (duplicate)"),
    )

    email_id = models.AutoField(primary_key=True)
    booking = models.ForeignKey(
        "travel_services.Booking",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_notifications",
    )
    notification_type = models.CharField(max_length=40, choices=NOTIFICATION_TYPES)
    recipient_type = models.CharField(
        max_length=20, choices=RECIPIENT_TYPES, default="customer"
    )
    recipient_email = models.EmailField(blank=True, default="")
    subject = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="QUEUED")
    error_message = models.TextField(blank=True, default="")
    has_attachment = models.BooleanField(default=False)
    retry_count = models.PositiveIntegerField(default=0)
    dedupe_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "email_notifications"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["status", "-created_at"], name="email_status_created_idx"
            ),
            models.Index(
                fields=["notification_type", "-created_at"],
                name="email_type_created_idx",
            ),
            models.Index(
                fields=["booking_id", "notification_type"],
                name="email_booking_type_idx",
            ),
        ]

    def __str__(self):
        return f"#{self.email_id} {self.notification_type} → {self.recipient_email} ({self.status})"

    @property
    def is_retryable(self):
        return self.status == "FAILED" and self.retry_count < 5

    def mark_sent(self):
        self.status = "SENT"
        self.error_message = ""
        self.sent_at = timezone.now()
        self.last_attempt_at = timezone.now()
        self.save(
            update_fields=[
                "status",
                "error_message",
                "sent_at",
                "last_attempt_at",
                "has_attachment",
                "updated_at",
            ]
        )

    def mark_failed(self, message):
        self.status = "FAILED"
        self.error_message = (message or "Unknown email delivery error")[:4000]
        self.retry_count = self.retry_count + 1
        self.last_attempt_at = timezone.now()
        self.save(
            update_fields=[
                "status",
                "error_message",
                "retry_count",
                "last_attempt_at",
                "has_attachment",
                "updated_at",
            ]
        )
