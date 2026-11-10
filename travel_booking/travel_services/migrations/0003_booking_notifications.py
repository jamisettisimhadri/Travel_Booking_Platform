import uuid
from decimal import Decimal

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

import travel_services.models


def populate_existing_bookings(apps, schema_editor):
    Booking = apps.get_model("travel_services", "Booking")
    for booking in Booking.objects.all().iterator():
        booking.booking_reference = f"TW-LEGACY-{booking.booking_id}"
        booking.verification_token = uuid.uuid4()
        booking.service_type = booking.item_type or "stay"
        booking.destination = booking.location or ""
        booking.travel_date = booking.check_in
        booking.return_date = booking.check_out
        booking.subtotal = booking.total_amount
        booking.save(
            update_fields=[
                "booking_reference",
                "verification_token",
                "service_type",
                "destination",
                "travel_date",
                "return_date",
                "subtotal",
            ]
        )


class Migration(migrations.Migration):

    dependencies = [
        ("travel_services", "0002_booking"),
    ]

    operations = [
        # Add unique fields without the constraint first, then fill existing
        # rows, then enforce uniqueness.
        migrations.AddField(
            model_name="booking",
            name="booking_reference",
            field=models.CharField(max_length=40, null=True, unique=False),
        ),
        migrations.AddField(
            model_name="booking",
            name="verification_token",
            field=models.UUIDField(null=True, unique=False),
        ),
        migrations.AddField(
            model_name="booking",
            name="service_type",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="booking",
            name="destination",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="booking",
            name="travel_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="return_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="subtotal",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="taxes",
            field=models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=10),
        ),
        migrations.AddField(
            model_name="booking",
            name="fees",
            field=models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=10),
        ),
        migrations.AddField(
            model_name="booking",
            name="guest_name",
            field=models.CharField(blank=True, default="", max_length=150),
        ),
        migrations.AddField(
            model_name="booking",
            name="guest_email",
            field=models.EmailField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="booking",
            name="guest_phone",
            field=models.CharField(blank=True, default="", max_length=30),
        ),
        migrations.AddField(
            model_name="booking",
            name="passenger_details",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="booking",
            name="payment_status",
            field=models.CharField(
                choices=[
                    ("PENDING", "Pending"),
                    ("PAID", "Paid"),
                    ("FAILED", "Failed"),
                    ("REFUNDED", "Refunded"),
                    ("PARTIALLY_REFUNDED", "Partially Refunded"),
                ],
                default="PENDING",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="booking",
            name="payment_reference",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="booking",
            name="payment_method",
            field=models.CharField(blank=True, default="", max_length=50),
        ),
        migrations.AddField(
            model_name="booking",
            name="paid_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="partner",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="bookings",
                to="travel_services.serviceprovider",
            ),
        ),
        migrations.AddField(
            model_name="booking",
            name="partner_name",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="booking",
            name="partner_email",
            field=models.EmailField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="booking",
            name="cancellation_policy",
            field=models.TextField(
                blank=True,
                default=(
                    "Free cancellation up to 48 hours before the experience starts. "
                    "Cancellations inside 48 hours may be non-refundable. Please contact "
                    "Tripway support to cancel or reschedule."
                ),
            ),
        ),
        migrations.AddField(
            model_name="booking",
            name="confirmed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="cancelled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="reminder_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking",
            name="confirmation_email_sent",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="booking",
            name="pending_email_sent",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="booking",
            name="updated_at",
            field=models.DateTimeField(auto_now=True, default=django.utils.timezone.now),
            preserve_default=False,
        ),
        migrations.RunPython(populate_existing_bookings, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="booking",
            name="booking_reference",
            field=models.CharField(
                default=travel_services.models.generate_booking_reference,
                editable=False,
                max_length=40,
                unique=True,
            ),
        ),
        migrations.AlterField(
            model_name="booking",
            name="verification_token",
            field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
        ),
        migrations.AlterField(
            model_name="booking",
            name="item_type",
            field=models.CharField(
                choices=[
                    ("stay", "Stay"),
                    ("trek", "Trek"),
                    ("adventure", "Adventure Tour"),
                    ("flight", "Flight"),
                    ("car_rental", "Car Rental"),
                    ("multi_city", "Multi-City Trip"),
                    ("train", "Train"),
                    ("bus", "Bus"),
                ],
                default="stay",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="booking",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("confirmed", "Confirmed"),
                    ("cancelled", "Cancelled"),
                    ("rescheduled", "Rescheduled"),
                    ("completed", "Completed"),
                ],
                default="confirmed",
                max_length=20,
            ),
        ),
    ]
