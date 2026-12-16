"""Regression tests for the Booking Invoice API authentication.

Covers the scenarios reported for ``GET /api/notifications/bookings/<id>/invoice/``:

* a signed-in owner gets the PDF (200)
* no credentials -> 401
* an invalid token -> 401
* a refresh token used where an access token is required -> 401
* another signed-in user -> 403
* an expired access token -> 401 (the frontend refreshes and retries)
"""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from travel_services.models import Booking
from travel_user.models import User


def make_user(email, first_name="Avery"):
    return User.objects.create(
        first_name=first_name,
        last_name="Traveller",
        email=email,
        password="not-used-in-this-test",
        phone_number="5550100",
    )


def make_booking(user, reference="TW-INV-1"):
    return Booking.objects.create(
        user=user,
        booking_reference=reference,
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


class BookingInvoiceAuthTests(TestCase):
    def setUp(self):
        self.owner = make_user("owner@example.test")
        self.other = make_user("other@example.test", first_name="Blake")
        self.booking = make_booking(self.owner)
        self.url = f"/api/notifications/bookings/{self.booking.pk}/invoice/"
        self.client = APIClient()

    def access_for(self, user):
        return str(RefreshToken.for_user(user).access_token)

    def test_owner_with_valid_access_token_gets_pdf(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.access_for(self.owner))

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_no_credentials_returns_401(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 401)

    def test_invalid_token_returns_401(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer not-a-real-token")

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 401)

    def test_refresh_token_in_authorization_header_returns_401(self):
        refresh = RefreshToken.for_user(self.owner)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + str(refresh))

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 401)
        self.assertIn("not valid", str(response.data).lower())

    def test_other_user_gets_403(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + self.access_for(self.other))

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_expired_access_token_returns_401(self):
        token = AccessToken.for_user(self.owner)
        token.set_exp(lifetime=timedelta(seconds=-1))
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + str(token))

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 401)

    def test_access_token_cookie_is_accepted(self):
        self.client.cookies["access_token"] = self.access_for(self.owner)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    @patch("travel_user.views.id_token.verify_oauth2_token")
    def test_google_login_token_downloads_invoice(self, verify_google):
        """A token minted by the Google login endpoint must work end to end."""
        verify_google.return_value = {
            "email": "google.user@example.test",
            "email_verified": True,
            "given_name": "Google",
            "family_name": "User",
            "picture": "",
            "sub": "google-sub-1",
        }

        login = self.client.post(
            "/api/auth/google-login/", {"token": "google-id-token"}, format="json"
        )
        self.assertEqual(login.status_code, 200, {
            "data": login.data,
            "authorization": login.wsgi_request.META.get("HTTP_AUTHORIZATION"),
            "cookies": dict(login.wsgi_request.COOKIES),
            "query": login.wsgi_request.META.get("QUERY_STRING"),
        })
        self.assertIn("access", login.data)
        self.assertIn("refresh", login.data)

        google_user = User.objects.get(email="google.user@example.test")
        booking = make_booking(google_user, reference="TW-GOOGLE-1")

        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer " + login.data["access"]
        )
        response = self.client.get(
            f"/api/notifications/bookings/{booking.pk}/invoice/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

        # The refresh token from the same login must mint a usable access token.
        refresh = self.client.post(
            "/api/auth/refresh/", {"refresh": login.data["refresh"]}, format="json"
        )
        self.assertEqual(refresh.status_code, 200, refresh.data)
        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer " + refresh.data["access"]
        )
        retried = self.client.get(
            f"/api/notifications/bookings/{booking.pk}/invoice/"
        )
        self.assertEqual(retried.status_code, 200)

    def test_refresh_endpoint_returns_new_access_token(self):
        refresh = str(RefreshToken.for_user(self.owner))

        response = self.client.post(
            "/api/auth/refresh/", {"refresh": refresh}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)

        # The freshly minted access token must work on the invoice endpoint.
        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer " + response.data["access"]
        )
        invoice = self.client.get(self.url)
        self.assertEqual(invoice.status_code, 200)
