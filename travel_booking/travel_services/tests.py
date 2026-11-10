"""Seat inventory and booking-flow tests for flights and buses."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from travel_services.models import (
    Booking,
    BookingSeat,
    BusSeat,
    BusService,
    FlightSeat,
    FlightService,
    ServiceProvider,
)
from travel_services.seats import (
    confirm_booking_seats,
    ensure_bus_seats,
    ensure_flight_seats,
    hold_seats,
    release_expired_holds,
)
from travel_user.models import User


def make_user(email, first="Avery"):
    return User.objects.create(
        first_name=first,
        last_name="Traveller",
        email=email,
        password="not-used-in-this-test",
        phone_number="5550100",
    )


def make_provider(user, name="Alpine Air"):
    return ServiceProvider.objects.create(
        user=user,
        business_name=name,
        address="Kathmandu",
        type_of_business="flight",
        contact_number="5550101",
        verification_status=True,
    )


def make_flight(provider, total_seats=60, price="100.00"):
    now = timezone.now() + timedelta(days=10)
    return FlightService.objects.create(
        vendor=provider,
        airline_name="Tripway Air",
        flight_number="TW-101",
        departure_airport="KTM",
        arrival_airport="DEL",
        departure_datetime=now,
        arrival_datetime=now + timedelta(hours=2),
        price=Decimal(price),
        total_seats=total_seats,
    )


def make_bus(provider, total_seats=12, price="50.00"):
    now = timezone.now() + timedelta(days=10)
    return BusService.objects.create(
        vendor=provider,
        bus_name="Himalaya Express",
        bus_number="HE-22",
        departure_location="Kathmandu",
        arrival_location="Pokhara",
        departure_datetime=now,
        arrival_datetime=now + timedelta(hours=7),
        price=Decimal(price),
        total_seats=total_seats,
        bus_type="sleeper",
        is_ac=True,
        boarding_points=["Kalanki", "Balaju"],
        dropping_points=["Lakeside", "Prithvi Chowk"],
    )


def booking_payload(flight, seats, guests=1):
    return {
        "service_type": "flight",
        "item_type": "flight",
        "service_id": flight.flight_service_id,
        "item_name": flight.flight_number,
        "location": flight.departure_airport,
        "destination": flight.arrival_airport,
        "check_in": timezone.localdate().isoformat(),
        "travel_date": timezone.localdate().isoformat(),
        "guests": guests,
        "price_per_night": str(flight.price),
        "guest_name": "Avery Traveller",
        "guest_email": "avery@example.test",
        "selected_seats": seats,
        "partner_id": flight.vendor_id,
    }


class FlightSeatInventoryTests(TestCase):
    def setUp(self):
        self.user = make_user("avery@example.test")
        self.provider = make_provider(self.user)
        self.flight = make_flight(self.provider)

    def test_inventory_is_generated_from_real_capacity(self):
        ensure_flight_seats(self.flight)
        seats = list(self.flight.seat_inventory.order_by("id"))

        self.assertEqual(len(seats), self.flight.total_seats)
        self.assertEqual(seats[0].cabin_class, "business")
        self.assertIn("economy", {seat.cabin_class for seat in seats})
        self.assertIn("premium_economy", {seat.cabin_class for seat in seats})
        self.assertEqual(seats[0].seat_type, "window")
        self.assertEqual(seats[1].seat_type, "middle")
        self.assertEqual(seats[2].seat_type, "aisle")
        self.assertEqual(len({seat.seat_number for seat in seats}), len(seats))

        # The generator is idempotent: a second call must not duplicate rows.
        ensure_flight_seats(self.flight)
        self.assertEqual(self.flight.seat_inventory.count(), self.flight.total_seats)

    def test_hold_and_confirm_moves_seat_from_held_to_booked(self):
        ensure_flight_seats(self.flight)
        seats = list(self.flight.seat_inventory.order_by("id")[:2])
        numbers = [seat.seat_number for seat in seats]
        booking = Booking.objects.create(
            user=self.user,
            item_type="flight",
            service_type="flight",
            item_name="TW-101",
            location="KTM",
            destination="DEL",
            check_in=timezone.localdate(),
            travel_date=timezone.localdate(),
            guests=2,
            price_per_night=Decimal("100.00"),
            subtotal=Decimal("200.00"),
            total_amount=Decimal("216.00"),
            guest_name="Avery Traveller",
            guest_email="avery@example.test",
            selected_seat_numbers=numbers,
        )

        charge = hold_seats(booking, "flight", seats)
        self.assertEqual(charge, sum((seat.surcharge for seat in seats), Decimal("0.00")))
        for seat in seats:
            seat.refresh_from_db()
            self.assertEqual(seat.status, "held")
            self.assertIsNotNone(seat.hold_expires_at)
        self.assertEqual(BookingSeat.objects.filter(booking=booking).count(), 2)

        ok, error = confirm_booking_seats(booking)
        self.assertTrue(ok, error)
        for seat in seats:
            seat.refresh_from_db()
            self.assertEqual(seat.status, "booked")
            self.assertIsNone(seat.hold_expires_at)

    def test_expired_holds_return_to_sale_and_cannot_be_confirmed(self):
        ensure_flight_seats(self.flight)
        seat = self.flight.seat_inventory.order_by("id").first()
        booking = Booking.objects.create(
            user=self.user,
            item_type="flight",
            service_type="flight",
            item_name="TW-101",
            location="KTM",
            destination="DEL",
            check_in=timezone.localdate(),
            travel_date=timezone.localdate(),
            guests=1,
            price_per_night=Decimal("100.00"),
            subtotal=Decimal("100.00"),
            total_amount=Decimal("108.00"),
            guest_name="Avery Traveller",
            guest_email="avery@example.test",
            selected_seat_numbers=[seat.seat_number],
        )
        hold_seats(booking, "flight", [seat])
        FlightSeat.objects.filter(pk=seat.pk).update(
            hold_expires_at=timezone.now() - timedelta(minutes=1)
        )

        released = release_expired_holds()
        self.assertGreaterEqual(released, 1)
        seat.refresh_from_db()
        self.assertEqual(seat.status, "available")
        self.assertFalse(BookingSeat.objects.filter(booking=booking).exists())

        ok, error = confirm_booking_seats(booking)
        self.assertFalse(ok)
        self.assertIn("seat", error.lower())


@override_settings(
    RAZORPAY_KEY_ID="rzp_test_example",
    RAZORPAY_KEY_SECRET="test-secret",
    RAZORPAY_CURRENCY="INR",
)
class SeatBookingApiTests(TestCase):
    def setUp(self):
        self.user = make_user("avery@example.test")
        self.other = make_user("other@example.test", first="Blake")
        self.provider = make_provider(self.user)
        self.flight = make_flight(self.provider)
        ensure_flight_seats(self.flight)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    @patch("travel_notifications.services.notify_new_booking_async")
    @patch("travel_notifications.services.notify_payment_success_async")
    def test_booking_holds_seat_and_razorpay_payment_confirms_it(self, _notify_payment, _notify_new):
        seat = self.flight.seat_inventory.filter(status="available").first()

        payload = booking_payload(self.flight, [seat.seat_number])
        payload["price_per_night"] = "1.00"
        response = self.client.post(
            "/api/bookings/",
            payload,
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        booking = Booking.objects.get(pk=response.data["booking"]["booking_id"])
        seat.refresh_from_db()
        self.assertEqual(seat.status, "held")
        self.assertEqual(booking.selected_seat_numbers, [seat.seat_number])
        self.assertEqual(
            response.data["booking"]["seat_charge"], str(seat.surcharge)
        )

        # A tampered browser price is ignored in favour of the stored fare.
        self.assertEqual(booking.price_per_night, self.flight.price)

        order = {
            "id": "order_test_123",
            "amount": int(booking.total_amount * 100),
            "currency": "INR",
        }
        with patch(
            "travel_notifications.views.razorpay_gateway.create_order",
            return_value=order,
        ):
            checkout = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/",
                {},
                format="json",
            )
        self.assertEqual(checkout.status_code, 200, checkout.data)
        self.assertEqual(checkout.data["order_id"], "order_test_123")
        booking.refresh_from_db()
        seat.refresh_from_db()
        self.assertEqual(booking.razorpay_order_id, "order_test_123")
        self.assertEqual(booking.payment_status, "PENDING")
        self.assertEqual(seat.status, "held")

        payment_entity = {
            "order_id": "order_test_123",
            "amount": int(booking.total_amount * 100),
            "currency": "INR",
            "status": "captured",
        }
        with patch(
            "travel_notifications.views.razorpay_gateway.verify_payment_signature",
            return_value=True,
        ), patch(
            "travel_notifications.views.razorpay_gateway.fetch_payment",
            return_value=payment_entity,
        ), patch(
            "travel_notifications.views.razorpay_gateway.refund_payment"
        ) as refund_mock:
            verified = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/verify/",
                {
                    "razorpay_order_id": "order_test_123",
                    "razorpay_payment_id": "pay_test_123",
                    "razorpay_signature": "sig_test_123",
                },
                format="json",
            )
        self.assertEqual(verified.status_code, 200, verified.data)
        refund_mock.assert_not_called()
        booking.refresh_from_db()
        seat.refresh_from_db()
        self.assertEqual(booking.payment_status, "PAID")
        self.assertEqual(booking.payment_method, "razorpay")
        self.assertEqual(booking.payment_currency, "INR")
        self.assertEqual(booking.razorpay_payment_id, "pay_test_123")
        self.assertEqual(seat.status, "booked")

        # A duplicate verification for the same payment is idempotent.
        duplicate = self.client.post(
            f"/api/notifications/bookings/{booking.pk}/pay/verify/",
            {
                "razorpay_order_id": "order_test_123",
                "razorpay_payment_id": "pay_test_123",
                "razorpay_signature": "sig_test_123",
            },
            format="json",
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.data)

    @patch("travel_notifications.services.notify_new_booking_async")
    def test_razorpay_bad_signature_does_not_confirm(self, _notify_new):
        seat = self.flight.seat_inventory.filter(status="available").first()
        created = self.client.post(
            "/api/bookings/",
            booking_payload(self.flight, [seat.seat_number]),
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        booking = Booking.objects.get(pk=created.data["booking"]["booking_id"])

        order = {
            "id": "order_test_bad",
            "amount": int(booking.total_amount * 100),
            "currency": "INR",
        }
        with patch(
            "travel_notifications.views.razorpay_gateway.create_order",
            return_value=order,
        ):
            checkout = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/",
                {},
                format="json",
            )
        self.assertEqual(checkout.status_code, 200, checkout.data)

        with patch(
            "travel_notifications.views.razorpay_gateway.verify_payment_signature",
            return_value=False,
        ):
            verified = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/verify/",
                {
                    "razorpay_order_id": "order_test_bad",
                    "razorpay_payment_id": "pay_test_bad",
                    "razorpay_signature": "invalid",
                },
                format="json",
            )
        self.assertEqual(verified.status_code, 400, verified.data)
        booking.refresh_from_db()
        seat.refresh_from_db()
        self.assertEqual(booking.payment_status, "PENDING")
        self.assertEqual(seat.status, "held")

    @patch("travel_notifications.services.notify_new_booking_async")
    @patch("travel_notifications.services.notify_generic_async")
    def test_payment_after_expiry_refunds_and_releases_hold(self, _notify_generic, _notify_new):
        seat = self.flight.seat_inventory.filter(status="available").first()
        created = self.client.post(
            "/api/bookings/",
            booking_payload(self.flight, [seat.seat_number]),
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        booking = Booking.objects.get(pk=created.data["booking"]["booking_id"])

        order = {
            "id": "order_test_expired",
            "amount": int(booking.total_amount * 100),
            "currency": "INR",
        }
        with patch(
            "travel_notifications.views.razorpay_gateway.create_order",
            return_value=order,
        ):
            checkout = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/",
                {},
                format="json",
            )
        self.assertEqual(checkout.status_code, 200, checkout.data)

        FlightSeat.objects.filter(pk=seat.pk).update(
            hold_expires_at=timezone.now() - timedelta(minutes=1)
        )
        payment_entity = {
            "order_id": "order_test_expired",
            "amount": int(booking.total_amount * 100),
            "currency": "INR",
            "status": "captured",
        }
        with patch(
            "travel_notifications.views.razorpay_gateway.verify_payment_signature",
            return_value=True,
        ), patch(
            "travel_notifications.views.razorpay_gateway.fetch_payment",
            return_value=payment_entity,
        ), patch(
            "travel_notifications.views.razorpay_gateway.refund_payment",
            return_value={},
        ) as refund_mock:
            verified = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/verify/",
                {
                    "razorpay_order_id": "order_test_expired",
                    "razorpay_payment_id": "pay_test_expired",
                    "razorpay_signature": "sig_valid",
                },
                format="json",
            )
        self.assertEqual(verified.status_code, 409, verified.data)
        refund_mock.assert_called_once()
        booking.refresh_from_db()
        seat.refresh_from_db()
        self.assertEqual(booking.payment_status, "FAILED")
        self.assertEqual(booking.razorpay_payment_id, "pay_test_expired")
        self.assertEqual(seat.status, "available")
        self.assertFalse(BookingSeat.objects.filter(booking=booking).exists())

    @patch("travel_notifications.services.notify_new_booking_async")
    @patch("travel_notifications.services.notify_generic_async")
    def test_payment_failure_releases_held_seat(self, _notify_generic, _notify_new):
        seat = self.flight.seat_inventory.filter(status="available").first()
        created = self.client.post(
            "/api/bookings/",
            booking_payload(self.flight, [seat.seat_number]),
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        booking = Booking.objects.get(pk=created.data["booking"]["booking_id"])

        order = {
            "id": "order_test_fail",
            "amount": int(booking.total_amount * 100),
            "currency": "INR",
        }
        with patch(
            "travel_notifications.views.razorpay_gateway.create_order",
            return_value=order,
        ):
            checkout = self.client.post(
                f"/api/notifications/bookings/{booking.pk}/pay/",
                {},
                format="json",
            )
        self.assertEqual(checkout.status_code, 200, checkout.data)

        failed = self.client.post(
            f"/api/notifications/bookings/{booking.pk}/pay/fail/",
            {
                "razorpay_payment_id": "pay_test_fail",
                "razorpay_order_id": "order_test_fail",
            },
            format="json",
        )
        self.assertEqual(failed.status_code, 200, failed.data)
        booking.refresh_from_db()
        seat.refresh_from_db()
        self.assertEqual(booking.payment_status, "FAILED")
        self.assertEqual(booking.razorpay_payment_id, "pay_test_fail")
        self.assertEqual(seat.status, "available")
        self.assertFalse(BookingSeat.objects.filter(booking=booking).exists())

    @patch("travel_notifications.services.notify_new_booking_async")
    def test_second_traveller_cannot_book_a_held_seat(self, _notify_new):
        seat = self.flight.seat_inventory.filter(status="available").first()
        first = self.client.post(
            "/api/bookings/",
            booking_payload(self.flight, [seat.seat_number]),
            format="json",
        )
        self.assertEqual(first.status_code, 201, first.data)

        other_client = APIClient()
        other_client.force_authenticate(self.other)
        second = other_client.post(
            "/api/bookings/",
            booking_payload(self.flight, [seat.seat_number]),
            format="json",
        )
        self.assertEqual(second.status_code, 409, second.data)
        self.assertEqual(Booking.objects.count(), 1)

    def test_seat_map_api_returns_live_availability(self):
        last_seat = self.flight.seat_inventory.order_by("id").last()
        last_seat.status = "booked"
        last_seat.save(update_fields=["status"])

        response = self.client.get(f"/api/seats/flight/{self.flight.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["service_type"], "flight")
        by_number = {seat["number"]: seat for seat in response.data["seats"]}
        self.assertEqual(by_number[last_seat.seat_number]["status"], "booked")
        self.assertEqual(len(by_number), self.flight.total_seats)


class BusSeatInventoryTests(TestCase):
    def setUp(self):
        self.user = make_user("avery@example.test")
        self.provider = make_provider(self.user, name="Himalaya Bus")
        self.bus = make_bus(self.provider)

    def test_bus_inventory_has_decks_kinds_and_points(self):
        ensure_bus_seats(self.bus)
        seats = list(self.bus.seat_inventory.order_by("id"))

        self.assertEqual(len(seats), self.bus.total_seats)
        self.assertEqual({seat.deck for seat in seats}, {"lower", "upper"})
        kinds = {seat.seat_kind for seat in seats}
        self.assertIn("single_sleeper", kinds)
        self.assertIn("double_sleeper", kinds)
        self.assertTrue(any(seat.ladies_reserved for seat in seats))

        client = APIClient()
        response = client.get(f"/api/seats/bus/{self.bus.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["meta"]["boarding_points"], ["Kalanki", "Balaju"])
        self.assertEqual(response.data["meta"]["dropping_points"], ["Lakeside", "Prithvi Chowk"])
        self.assertEqual(len(response.data["seats"]), self.bus.total_seats)

    def test_bus_seat_rows_are_distinct_for_each_deck(self):
        ensure_bus_seats(self.bus)
        numbers = list(self.bus.seat_inventory.values_list("seat_number", flat=True))
        self.assertEqual(len(numbers), len(set(numbers)))
