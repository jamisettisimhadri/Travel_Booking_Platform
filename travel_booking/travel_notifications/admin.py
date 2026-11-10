from django.contrib import admin

from .models import EmailNotification


@admin.register(EmailNotification)
class EmailNotificationAdmin(admin.ModelAdmin):
    list_display = (
        "email_id",
        "booking",
        "notification_type",
        "recipient_type",
        "recipient_email",
        "status",
        "sent_at",
        "retry_count",
    )
    list_filter = ("status", "notification_type", "recipient_type")
    search_fields = ("recipient_email", "subject", "booking__booking_reference")
    readonly_fields = (
        "email_id",
        "dedupe_key",
        "sent_at",
        "last_attempt_at",
        "created_at",
        "updated_at",
        "retry_count",
    )
    date_hierarchy = "created_at"
