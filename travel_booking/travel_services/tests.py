"""Seat inventory and booking-flow tests for flights and buses."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from travel_services.models import (
    Booking,
    BookingSeat,
    BusSeat,
    BusService,
    FlightSeat,
    FlightService,
    HotelService,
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


def make_listing(provider, name, category, price, metadata=None, rating="4.5", location="Goa", property_type="", amenities=""):
    return HotelService.objects.create(
        vendor=provider,
        room_type=name,
        category=category,
        property_type=property_type,
        location=location,
        amenities=amenities,
        metadata=metadata or {},
        rating=rating,
        total_rooms=5,
        available_rooms=5,
        room_price=Decimal(price),
        approval_status="APPROVED",
        publication_status="PUBLISHED",
        is_active=True,
        operational_status="Active",
    )


def at_hour(hour, days=10):
    value = timezone.localtime(timezone.now()) + timedelta(days=days)
    return value.replace(hour=hour, minute=0, second=0, microsecond=0)


def make_flight_row(provider, number, airline, dep_hour, arr_hour, stops, classes, baggage, rating, price):
    departure = at_hour(dep_hour)
    arrival_base = departure if arr_hour > dep_hour else departure + timedelta(days=1)
    arrival = arrival_base.replace(hour=arr_hour, minute=0, second=0, microsecond=0)
    return FlightService.objects.create(
        vendor=provider,
        airline_name=airline,
        flight_number=number,
        departure_airport="KTM",
        arrival_airport="DEL",
        departure_datetime=departure,
        arrival_datetime=arrival,
        price=Decimal(price),
        total_seats=40,
        stops=stops,
        travel_classes=classes,
        baggage_allowance=baggage,
        rating=rating,
    )


def make_bus_row(provider, number, name, price, bus_type, is_ac, is_volvo, bus_category, rating, boarding, dropping, dep_hour=9, arr_hour=15):
    departure = at_hour(dep_hour)
    arrival_base = departure if arr_hour > dep_hour else departure + timedelta(days=1)
    arrival = arrival_base.replace(hour=arr_hour, minute=0, second=0, microsecond=0)
    return BusService.objects.create(
        vendor=provider,
        bus_name=name,
        bus_number=number,
        departure_location="Kathmandu",
        arrival_location="Pokhara",
        departure_datetime=departure,
        arrival_datetime=arrival,
        price=Decimal(price),
        total_seats=30,
        bus_type=bus_type,
        is_ac=is_ac,
        is_volvo=is_volvo,
        bus_category=bus_category,
        rating=rating,
        boarding_points=boarding,
        dropping_points=dropping,
    )


def facet_map(rows):
    return {row["value"]: row["count"] for row in rows}


class CategoryFilterAPITests(TestCase):
    """Dynamic category filters, multi-select semantics and facet counts."""

    def setUp(self):
        cache.clear()
        HotelService.objects.all().delete()
        FlightService.objects.all().delete()
        BusService.objects.all().delete()
        Booking.objects.all().delete()
        ServiceProvider.objects.all().delete()
        User.objects.all().delete()

        self.user = make_user("filters@example.test")
        self.provider = make_provider(self.user, name="Filter Fleet")
        self.client = APIClient()

        self.car_suv_electric = make_listing(
            self.provider, "Electric SUV", "car_rental", "120",
            {"car_type": "SUV", "fuel_type": "Electric", "transmission": "Automatic", "seating_capacity": "5", "ac": "AC"},
            rating="4.8", location="Goa", property_type="Car Rental", amenities="GPS, Insurance",
        )
        self.car_sedan_petrol = make_listing(
            self.provider, "Petrol Sedan", "car_rental", "60",
            {"car_type": "Sedan", "fuel_type": "Petrol", "transmission": "Manual", "seating_capacity": "5", "ac": "Non-AC"},
            rating="4.2", location="Jaipur", property_type="Car Rental", amenities="Bluetooth",
        )
        self.car_suv_diesel = make_listing(
            self.provider, "Diesel SUV", "car_rental", "160",
            {"car_type": "SUV", "fuel_type": "Diesel", "transmission": "Automatic", "seating_capacity": "7", "ac": "AC"},
            rating="4.6", location="Delhi", property_type="Car Rental", amenities="GPS",
        )

        self.bike_sports = make_listing(
            self.provider, "Sports 150", "bike_rental", "30",
            {"bike_type": "Sports", "engine_capacity": "150cc", "fuel_type": "Petrol", "transmission": "Manual", "mileage": 45},
            rating="4.6", location="Goa", property_type="Bike Rental",
        )
        self.bike_scooter = make_listing(
            self.provider, "Electric Scooter", "bike_rental", "20",
            {"bike_type": "Scooter", "engine_capacity": "100cc", "fuel_type": "Electric", "transmission": "Automatic", "mileage": 150},
            rating="4.3", location="Mumbai", property_type="Bike Rental",
        )
        self.bike_cruiser = make_listing(
            self.provider, "Highway Cruiser", "bike_rental", "55",
            {"bike_type": "Cruiser", "engine_capacity": "350cc+", "fuel_type": "Petrol", "transmission": "Manual", "mileage": 30},
            rating="4.8", location="Leh", property_type="Bike Rental",
        )

        self.flight_airone_nonstop = make_flight_row(
            self.provider, "FA-100", "AirOne", 8, 10, 0, "Economy", "20 kg", "4.8", "100"
        )
        self.flight_airtwo_one_stop = make_flight_row(
            self.provider, "FB-200", "AirTwo", 14, 18, 1, "Economy,Premium Economy", "25 kg", "4.4", "180"
        )
        self.flight_airone_two_stop = make_flight_row(
            self.provider, "FA-300", "AirOne", 22, 23, 2, "Economy,Business", "30 kg", "4.7", "300"
        )

        self.bus_volvo = make_bus_row(
            self.provider, "BUS-1", "Volvo Sleeper", "50", "sleeper", True, True, "Luxury", "4.8",
            ["Kalanki", "Balaju"], ["Lakeside"], dep_hour=8, arr_hour=15,
        )
        self.bus_standard = make_bus_row(
            self.provider, "BUS-2", "Standard Seater", "20", "seater", False, False, "Standard", "4.2",
            ["Gongabu"], ["Baglung"], dep_hour=10, arr_hour=18,
        )
        self.bus_semi = make_bus_row(
            self.provider, "BUS-3", "AC Semi-Sleeper", "35", "semi_sleeper", True, False, "Standard", "4.5",
            ["Kalanki"], ["Lakeside", "Prithvi Chowk"], dep_hour=20, arr_hour=23,
        )

    def property_search(self, **params):
        payload = {"category": "car_rental"}
        payload.update(params)
        response = self.client.get("/api/properties/", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def transport_search(self, category, **params):
        payload = {"category": category}
        payload.update(params)
        response = self.client.get("/api/search/", payload)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_car_filters_are_multi_select_and_grouped_with_and(self):
        self.assertEqual(self.property_search()["count"], 3)
        # Repeated values inside one group are OR-ed.
        self.assertEqual(self.property_search(car_type=["SUV", "Sedan"])["count"], 3)
        self.assertEqual(self.property_search(car_type=["SUV"])["count"], 2)
        # Different groups are AND-ed.
        self.assertEqual(self.property_search(car_type=["SUV"], fuel_type=["Diesel"])["count"], 1)
        self.assertEqual(self.property_search(transmission=["Automatic"], seating_capacity=["7"])["count"], 1)
        self.assertEqual(self.property_search(ac=["Non-AC"])["count"], 1)
        self.assertEqual(self.property_search(min_rating="4.5")["count"], 2)

    def test_car_facets_report_category_options_and_counts(self):
        facets = self.property_search()["facets"]
        self.assertEqual(facet_map(facets["car_types"]), {"SUV": 2, "Sedan": 1})
        self.assertEqual(facet_map(facets["fuel_types"]), {"Petrol": 1, "Diesel": 1, "Electric": 1})
        self.assertEqual(facet_map(facets["car_transmissions"]), {"Automatic": 2, "Manual": 1})
        self.assertEqual(facet_map(facets["seating_capacities"]), {"5": 2, "7": 1})
        self.assertEqual(facet_map(facets["ac_options"]), {"AC": 2, "Non-AC": 1})

    def test_bike_filters_include_engine_and_mileage_range(self):
        payload = self.property_search(category="bike_rental")
        self.assertEqual(payload["count"], 3)

        payload = self.property_search(category="bike_rental", bike_type=["Scooter"], fuel_type=["Electric"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["results"][0]["name"], "Electric Scooter")

        # OR within the bike-type group.
        payload = self.property_search(category="bike_rental", bike_type=["Sports", "Cruiser"])
        self.assertEqual(payload["count"], 2)

        payload = self.property_search(category="bike_rental", engine_capacity=["350cc+"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["results"][0]["name"], "Highway Cruiser")

        payload = self.property_search(category="bike_rental", mileage_min="40", mileage_max="60")
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["results"][0]["name"], "Sports 150")

        facets = payload["facets"]
        self.assertEqual(facet_map(facets["bike_types"]), {"Sports": 1, "Scooter": 1, "Cruiser": 1})
        self.assertEqual(facet_map(facets["engine_capacities"]), {"150cc": 1, "100cc": 1, "350cc+": 1})
        self.assertEqual(facet_map(facets["bike_fuel_types"]), {"Petrol": 2, "Electric": 1})

    def test_flight_filters_time_buckets_stops_class_and_baggage(self):
        self.assertEqual(self.transport_search("flight")["count"], 3)
        self.assertEqual(self.transport_search("flight", airline=["AirOne"])["count"], 2)
        # OR within stops.
        self.assertEqual(self.transport_search("flight", stops=["0", "1"])["count"], 2)
        self.assertEqual(self.transport_search("flight", stops=["2+"])["count"], 1)
        self.assertEqual(self.transport_search("flight", travel_class=["Business"])["count"], 1)
        self.assertEqual(self.transport_search("flight", baggage=["25 kg"])["count"], 1)
        self.assertEqual(self.transport_search("flight", departure_time=["morning"])["count"], 1)
        self.assertEqual(self.transport_search("flight", departure_time=["afternoon"])["count"], 1)
        self.assertEqual(self.transport_search("flight", departure_time=["night"])["count"], 1)
        self.assertEqual(self.transport_search("flight", min_rating="4.6")["count"], 2)

        facets = self.transport_search("flight")["facets"]
        self.assertEqual(facet_map(facets["airlines"]), {"AirOne": 2, "AirTwo": 1})
        self.assertEqual(facet_map(facets["stops"]), {"0": 1, "1": 1, "2+": 1})
        self.assertEqual(facet_map(facets["travel_classes"]), {"Economy": 3, "Premium Economy": 1, "Business": 1})
        self.assertEqual(facet_map(facets["departure_times"]), {"morning": 1, "afternoon": 1, "night": 1})

    def test_bus_filters_and_facets(self):
        self.assertEqual(self.transport_search("bus")["count"], 3)
        self.assertEqual(self.transport_search("bus", bus_type=["volvo"])["count"], 1)
        self.assertEqual(self.transport_search("bus", seating_type=["sleeper"], bus_category=["Luxury"])["count"], 1)
        self.assertEqual(self.transport_search("bus", seating_type=["seater", "semi_sleeper"])["count"], 2)
        self.assertEqual(self.transport_search("bus", boarding_point=["Kalanki"])["count"], 2)
        self.assertEqual(self.transport_search("bus", dropping_point=["Lakeside"])["count"], 2)
        self.assertEqual(self.transport_search("bus", max_price="30")["count"], 1)
        self.assertEqual(self.transport_search("bus", min_rating="4.5")["count"], 2)

        facets = self.transport_search("bus")["facets"]
        self.assertEqual(facet_map(facets["bus_types"]), {"ac": 2, "non_ac": 1, "volvo": 1})
        self.assertEqual(facet_map(facets["seating_types"]), {"sleeper": 1, "semi_sleeper": 1, "seater": 1})
        self.assertEqual(facet_map(facets["bus_categories"]), {"Luxury": 1, "Standard": 2})
        self.assertEqual(facet_map(facets["boarding_points"])["Kalanki"], 2)
        self.assertEqual(facet_map(facets["dropping_points"])["Lakeside"], 2)


class ListingDetailPayloadTests(TestCase):
    """Detail payloads expose only the DB-backed fields each category needs."""

    def setUp(self):
        self.client = APIClient()
        self.user = make_user("details@example.test")
        self.provider = make_provider(self.user, name="Detail Fleet")

        self.bike = make_listing(
            self.provider, "Harley Street 750", "bike_rental", "55",
            {"bike_type": "Cruiser", "engine_capacity": "350cc+", "fuel_type": "Petrol",
             "transmission": "Manual", "mileage": 30},
            rating="4.9", location="Jaipur", property_type="Bike Rental",
            amenities="Helmet, Leather Saddle Bags, Roadside Assistance",
        )
        self.car = make_listing(
            self.provider, "Electric SUV", "car_rental", "120",
            {"car_type": "SUV", "fuel_type": "Electric", "transmission": "Automatic",
             "seating_capacity": "7", "ac": "AC"},
            rating="4.8", location="Goa", property_type="Car Rental", amenities="GPS, Insurance",
        )
        self.stay = make_listing(
            self.provider, "Heritage Stay", "stay", "90",
            {"check_in_time": "14:00 PM", "check_out_time": "11:00 AM"},
            rating="4.7", location="Hyderabad", property_type="Eco Lodge", amenities="WiFi, Breakfast",
        )
        self.flight = make_flight_row(
            self.provider, "FA-100", "AirOne", 8, 10, 0, "Economy,Business", "25 kg", "4.8", "100"
        )
        self.bus = make_bus_row(
            self.provider, "BUS-9", "Volvo Sleeper", "50", "sleeper", True, True, "Luxury", "4.8",
            ["Kalanki", "Balaju"], ["Lakeside", "Prithvi Chowk"],
        )

    def test_bike_detail_uses_bike_fields_from_database(self):
        response = self.client.get(f"/api/properties/{self.bike.pk}/")
        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(data["service_id"], self.bike.pk)
        self.assertEqual(data["seating_capacity"], "2")
        self.assertTrue(data["helmet_available"])
        self.assertEqual(data["available_rooms"], 5)
        self.assertEqual(data["metadata"]["bike_type"], "Cruiser")
        self.assertEqual(data["metadata"]["engine_capacity"], "350cc+")
        self.assertIn("Leather Saddle Bags", data["amenities"])
        self.assertNotIn("check_in_time", data["metadata"])

    def test_car_and_stay_details_expose_their_own_fields(self):
        car = self.client.get(f"/api/properties/{self.car.pk}/").data
        self.assertEqual(car["seating_capacity"], "7")
        self.assertEqual(car["metadata"]["car_type"], "SUV")
        self.assertIsNone(car["helmet_available"])

        stay = self.client.get(f"/api/properties/{self.stay.pk}/").data
        self.assertEqual(stay["check_in_time"], "14:00 PM")
        self.assertEqual(stay["check_out_time"], "11:00 AM")
        self.assertEqual(stay["max_guests"], 2)
        self.assertEqual(stay["available_rooms"], 5)

    def test_flight_transport_detail_payload(self):
        response = self.client.get(f"/api/transport/flight-{self.flight.pk}/")
        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(data["id"], f"flight-{self.flight.pk}")
        self.assertEqual(data["service_id"], self.flight.pk)
        self.assertEqual(data["airline"], "AirOne")
        self.assertEqual(data["stops_label"], "Non-stop")
        self.assertEqual(data["travel_classes"], ["Economy", "Business"])
        self.assertEqual(data["available_seats"], 40)
        self.assertEqual(data["vendor"], "Detail Fleet")
        self.assertTrue(data["departure_date"])

    def test_bus_transport_detail_payload(self):
        response = self.client.get(f"/api/transport/bus-{self.bus.pk}/")
        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(data["service_id"], self.bus.pk)
        self.assertEqual(data["bus_type_label"], "Sleeper")
        self.assertEqual(data["bus_type_name"], "Volvo \u00b7 Luxury")
        self.assertEqual(data["boarding_points"], ["Kalanki", "Balaju"])
        self.assertEqual(data["dropping_points"], ["Lakeside", "Prithvi Chowk"])
        self.assertEqual(data["available_seats"], 30)

    def test_unknown_transport_detail_returns_404(self):
        response = self.client.get("/api/transport/flight-999999/")
        self.assertEqual(response.status_code, 404)
        response = self.client.get("/api/transport/unknown-1/")
        self.assertEqual(response.status_code, 404)
