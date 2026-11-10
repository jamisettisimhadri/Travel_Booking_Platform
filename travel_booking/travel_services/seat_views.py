"""Public, read-only seat map APIs for scheduled flights and buses."""
from django.shortcuts import get_object_or_404
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from travel_booking.throttling import SearchThrottle

from .models import BusService, FlightService
from .seats import (
    BUS_DECK_LABELS,
    FLIGHT_CABIN_LABELS,
    HOLD_MINUTES,
    bus_seat_payload,
    ensure_bus_seats,
    ensure_flight_seats,
    flight_seat_payload,
    release_expired_holds,
)


def _public_flights():
    return FlightService.objects.select_related("vendor").filter(
        vendor__verification_status=True,
        vendor__user__active=True,
    )


def _public_buses():
    return BusService.objects.select_related("vendor").filter(
        vendor__verification_status=True,
        vendor__user__active=True,
    )


class FlightSeatMapAPI(APIView):
    """Return the live seat inventory for one flight."""

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request, pk):
        release_expired_holds()
        flight = get_object_or_404(_public_flights(), pk=pk)
        ensure_flight_seats(flight)
        seats = list(flight.seat_inventory.order_by("id"))
        return Response(
            {
                "service_type": "flight",
                "service_id": flight.flight_service_id,
                "title": f"{flight.airline_name} {flight.flight_number}",
                "subtitle": f"{flight.departure_airport} \u2192 {flight.arrival_airport}",
                "hold_minutes": HOLD_MINUTES,
                "meta": {
                    "airline_name": flight.airline_name,
                    "flight_number": flight.flight_number,
                    "departure_airport": flight.departure_airport,
                    "arrival_airport": flight.arrival_airport,
                    "departure_datetime": flight.departure_datetime.isoformat(),
                    "arrival_datetime": flight.arrival_datetime.isoformat(),
                    "fare": str(flight.price),
                    "cabin_labels": FLIGHT_CABIN_LABELS,
                },
                "seats": [flight_seat_payload(seat) for seat in seats],
            }
        )


class BusSeatMapAPI(APIView):
    """Return the live berth/seat inventory and boarding points for one bus."""

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request, pk):
        release_expired_holds()
        bus = get_object_or_404(_public_buses(), pk=pk)
        ensure_bus_seats(bus)
        seats = list(bus.seat_inventory.order_by("id"))
        boarding = bus.boarding_points or [bus.departure_location]
        dropping = bus.dropping_points or [bus.arrival_location]
        return Response(
            {
                "service_type": "bus",
                "service_id": bus.bus_service_id,
                "title": f"{bus.bus_name} {bus.bus_number}",
                "subtitle": f"{bus.departure_location} \u2192 {bus.arrival_location}",
                "hold_minutes": HOLD_MINUTES,
                "meta": {
                    "bus_name": bus.bus_name,
                    "bus_number": bus.bus_number,
                    "bus_type": bus.bus_type,
                    "is_ac": bus.is_ac,
                    "departure_location": bus.departure_location,
                    "arrival_location": bus.arrival_location,
                    "departure_datetime": bus.departure_datetime.isoformat(),
                    "arrival_datetime": bus.arrival_datetime.isoformat(),
                    "fare": str(bus.price),
                    "boarding_points": boarding,
                    "dropping_points": dropping,
                    "deck_labels": BUS_DECK_LABELS,
                },
                "seats": [bus_seat_payload(seat) for seat in seats],
            }
        )
