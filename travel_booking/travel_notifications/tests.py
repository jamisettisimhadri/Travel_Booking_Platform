from unittest.mock import patch

from django.test import TestCase, override_settings

from travel_services.models import Booking
from travel_user.models import User

from .models import EmailNotification
from .services import booking_email_status, notify_payment_success, send_notification


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
    EMAIL_HOST="smtp.example.test",
    EMAIL_PORT=587,
    EMAIL_HOST_USER="mailer@example.test",
    EMAIL_HOST_PASSWORD="app-password",
    DEFAULT_FROM_EMAIL="Tripway <mailer@example.test>",
)
class BookingEmailTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(
            first_name="Avery",
            last_name="Traveller",
            email="avery@example.test",
            password="not-used-in-this-test",
            phone_number="5550100",
        )
        self.booking = Booking.objects.create(
            user=self.user,
            item_type="stay",
            service_type="stay",
            item_name="Alpine Lodge",
            location="Himalaya",
            destination="Himalaya",
            check_in="2027-01-10",
            check_out="2027-01-12",
            travel_date="2027-01-10",
            return_date="2027-01-12",
            guests=2,
            total_amount="250.00",
            guest_name="Avery Traveller",
            guest_email="avery@example.test",
            partner_name="Alpine Lodges",
            partner_email="vendor@example.test",
            payment_status="PAID",
            status="confirmed",
        )

    @patch("travel_notifications.services.EmailMultiAlternatives")
    def test_payment_sends_one_customer_confirmation_and_audits_it(self, email_class):
        email_class.return_value.send.return_value = 1

        notify_payment_success(self.booking)

        self.assertEqual(email_class.return_value.send.call_count, 1)
        log = EmailNotification.objects.get(
            booking=self.booking,
            notification_type="booking_confirmed",
            recipient_type="customer",
        )
        self.assertEqual(log.status, "SENT")
        self.assertEqual(booking_email_status(self.booking), "sent")
        self.assertFalse(
            EmailNotification.objects.filter(
                booking=self.booking, notification_type="payment_successful"
            ).exists()
        )

    @patch("travel_notifications.services.EmailMultiAlternatives")
    def test_vendor_template_excludes_payment_details(self, email_class):
        email_class.return_value.send.return_value = 1

        send_notification(
            self.booking,
            "partner_new_booking",
            recipient_type="partner",
        )

        html = email_class.return_value.attach_alternative.call_args.args[0]
        self.assertIn("Customer contact", html)
        self.assertNotIn("Payment reference", html)
        self.assertNotIn("Payment method", html)

    @patch("travel_notifications.services.EmailMultiAlternatives")
    def test_smtp_failure_is_logged_without_losing_booking(self, email_class):
        email_class.return_value.send.side_effect = OSError("SMTP credentials rejected")

        log = send_notification(self.booking, "booking_confirmed")

        self.assertEqual(log.status, "FAILED")
        self.assertIn("credentials rejected", log.error_message)
        self.assertTrue(Booking.objects.filter(pk=self.booking.pk).exists())
        self.assertEqual(booking_email_status(self.booking), "failed")

    def test_missing_customer_email_is_logged_without_attempting_smtp(self):
        self.booking.guest_email = ""
        self.booking.user.email = ""
        self.booking.user.save(update_fields=["email"])
        self.booking.save(update_fields=["guest_email"])

        log = send_notification(self.booking, "booking_confirmed")

        self.assertEqual(log.status, "FAILED")
        self.assertIn("No customer email", log.error_message)
        self.assertTrue(Booking.objects.filter(pk=self.booking.pk).exists())
