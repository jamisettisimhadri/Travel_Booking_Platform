"""Seat inventory generation and lifecycle helpers for scheduled transport.

Seat rows are generated lazily from each trip's real ``total_seats`` capacity
and then owned by the database. A seat is only ever in one of four states:

``available``    nobody owns it and it can be selected
``held``         temporarily reserved by a pending booking until the hold expires
``booked``       paid for by a confirmed booking
``unavailable``  withdrawn from sale by the operator

All transitions use ``select_for_update()`` so two travellers cannot reserve the
same seat concurrently. Nothing here depends on hard-coded booked-seat data.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .models import BookingSeat, BusSeat, FlightSeat

HOLD_MINUTES = 15
AISLE = " "

SEAT_STATUS_LABELS = {
    "available": "Available",
    "held": "Held",
    "booked": "Booked",
    "unavailable": "Unavailable",
}

FLIGHT_CABIN_LABELS = {
    "business": "Business Class",
    "premium_economy": "Premium Economy",
    "economy": "Economy",
}

BUS_KIND_LABELS = {
    "seater": "Seater",
    "semi_sleeper": "Semi-Sleeper",
    "single_sleeper": "Single Sleeper",
    "double_sleeper": "Double Sleeper",
}

BUS_DECK_LABELS = {"lower": "Lower Deck", "upper": "Upper Deck"}


def normalize_seat_numbers(raw):
    """Accept a JSON list or a comma-separated string and return clean values."""
    if raw is None:
        return []
    if isinstance(raw, str):
        values = raw.replace(";", ",").split(",")
    elif isinstance(raw, (list, tuple, set)):
        values = []
        for entry in raw:
            if isinstance(entry, str):
                values.extend(entry.replace(";", ",").split(","))
            else:
                values.append(str(entry))
    else:
        values = [str(raw)]

    cleaned = []
    for value in values:
        seat = str(value).strip().upper()
        if seat and seat not in cleaned:
            cleaned.append(seat)
    return cleaned


def parse_service_id(value):
    """Extract a numeric service id from ``12`` or ``flight-12`` style values."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else None


def _release_query(model, service_field=None, service_id=None):
    now = timezone.now()
    queryset = model.objects.filter(status="held", hold_expires_at__lte=now)
    if service_field and service_id is not None:
        queryset = queryset.filter(**{service_field: service_id})
    return queryset


def release_expired_seats(model, service_field=None, service_id=None):
    """Return expired holds to sale and remove their stale reservations.

    Removing the ``BookingSeat`` rows is important: an old pending booking must
    not be able to confirm a seat after the hold has expired and the seat has
    been offered to somebody else.
    """
    expired_ids = list(
        _release_query(model, service_field, service_id).values_list("pk", flat=True)
    )
    if not expired_ids:
        return 0
    if model is FlightSeat:
        BookingSeat.objects.filter(flight_seat_id__in=expired_ids).delete()
    else:
        BookingSeat.objects.filter(bus_seat_id__in=expired_ids).delete()
    return model.objects.filter(pk__in=expired_ids).update(
        status="available", hold_expires_at=None
    )


def release_expired_holds():
    """Housekeeping entry point used by the seat map and management command."""
    return release_expired_seats(FlightSeat) + release_expired_seats(BusSeat)


def _flight_seat_rows(flight):
    letters = ("A", "B", "C", "D", "E", "F")
    total = max(1, int(flight.total_seats or 1))
    row_count = max(1, (total + len(letters) - 1) // len(letters))
    rows = []
    for row in range(row_count):
        # Cabins are assigned per row so a row never straddles two cabins.
        ratio = Decimal(row) / Decimal(row_count)
        if ratio < Decimal("0.12"):
            cabin = "business"
        elif ratio < Decimal("0.30"):
            cabin = "premium_economy"
        else:
            cabin = "economy"
        for letter_index, position in enumerate(letters):
            index = row * len(letters) + letter_index
            if index >= total:
                break
            if position in ("A", "F"):
                seat_type = "window"
            elif position in ("C", "D"):
                seat_type = "aisle"
            else:
                seat_type = "middle"
            if cabin == "business":
                surcharge = Decimal("85.00")
            elif cabin == "premium_economy":
                surcharge = Decimal("35.00")
            elif seat_type == "window":
                surcharge = Decimal("12.00")
            else:
                surcharge = Decimal("0.00")
            rows.append(
                FlightSeat(
                    flight=flight,
                    seat_number=f"{row + 1}{position}",
                    cabin_class=cabin,
                    seat_type=seat_type,
                    surcharge=surcharge,
                )
            )
    return rows


def _bus_seat_rows(bus):
    total = max(1, int(bus.total_seats or 1))
    bus_type = (bus.bus_type or "semi_sleeper").lower()
    two_decks = bus_type in ("sleeper", "semi_sleeper")
    per_deck = (total + 1) // 2 if two_decks else total
    rows = []
    for index in range(total):
        deck = "lower" if not two_decks or index < per_deck else "upper"
        number = (index % per_deck) + 1 if two_decks else index + 1
        if bus_type == "sleeper":
            kind = "single_sleeper" if index % 4 in (0, 3) else "double_sleeper"
        elif bus_type == "semi_sleeper":
            kind = "semi_sleeper" if deck == "lower" else (
                "single_sleeper" if index % 4 in (0, 3) else "double_sleeper"
            )
        else:
            kind = "seater"
        if deck == "upper":
            surcharge = Decimal("20.00")
        elif kind in ("single_sleeper", "double_sleeper"):
            surcharge = Decimal("10.00")
        else:
            surcharge = Decimal("0.00")
        rows.append(
            BusSeat(
                bus=bus,
                seat_number=f"{'L' if deck == 'lower' else 'U'}{number}",
                deck=deck,
                seat_kind=kind,
                ladies_reserved=index % 11 == 0,
                surcharge=surcharge,
            )
        )
    return rows


def _ensure_inventory(model, service_field, service, make_rows):
    release_expired_seats(model, service_field, service.pk)
    if model.objects.filter(**{service_field: service.pk}).exists():
        return
    try:
        with transaction.atomic():
            model.objects.bulk_create(
                make_rows(), ignore_conflicts=True, batch_size=200
            )
    except IntegrityError:
        # A concurrent request created the same rows first; that is fine.
        pass
    release_expired_seats(model, service_field, service.pk)


def ensure_flight_seats(flight):
    _ensure_inventory(FlightSeat, "flight_id", flight, lambda: _flight_seat_rows(flight))


def ensure_bus_seats(bus):
    _ensure_inventory(BusSeat, "bus_id", bus, lambda: _bus_seat_rows(bus))


def flight_seat_payload(seat):
    return {
        "id": seat.pk,
        "number": seat.seat_number,
        "cabin_class": seat.cabin_class,
        "cabin_label": FLIGHT_CABIN_LABELS.get(seat.cabin_class, seat.cabin_class),
        "seat_type": seat.seat_type,
        "seat_type_label": seat.get_seat_type_display(),
        "surcharge": str(seat.surcharge),
        "status": seat.status,
        "status_label": SEAT_STATUS_LABELS.get(seat.status, seat.status),
        "hold_expires_at": seat.hold_expires_at.isoformat() if seat.hold_expires_at else None,
    }


def bus_seat_payload(seat):
    return {
        "id": seat.pk,
        "number": seat.seat_number,
        "deck": seat.deck,
        "deck_label": BUS_DECK_LABELS.get(seat.deck, seat.deck),
        "seat_kind": seat.seat_kind,
        "seat_kind_label": BUS_KIND_LABELS.get(seat.seat_kind, seat.seat_kind),
        "ladies_reserved": seat.ladies_reserved,
        "surcharge": str(seat.surcharge),
        "status": seat.status,
        "status_label": SEAT_STATUS_LABELS.get(seat.status, seat.status),
        "hold_expires_at": seat.hold_expires_at.isoformat() if seat.hold_expires_at else None,
    }


def seat_model_for(service_type):
    if service_type == "flight":
        return FlightSeat, "flight_id"
    if service_type == "bus":
        return BusSeat, "bus_id"
    return None, None


def lock_selected_seats(service_type, service, seat_numbers, booking=None):
    """Lock and validate seats for one booking.

    Must be called inside a transaction. Returns ``(seats, error)``. The caller
    receives an error string when any seat is missing or no longer available.
    """
    model, field = seat_model_for(service_type)
    if model is None:
        return [], "Seat selection is not supported for this service."

    release_expired_seats(model, field, service.pk)
    seats = list(
        model.objects.select_for_update().filter(
            **{field: service.pk}, seat_number__in=seat_numbers
        )
    )
    found = {seat.seat_number for seat in seats}
    missing = [number for number in seat_numbers if number not in found]
    if missing:
        return [], f"Seat {', '.join(missing)} does not exist on this service."

    unavailable = [
        seat.seat_number for seat in seats if seat.status != "available"
    ]
    if unavailable:
        return [], (
            f"Seat {', '.join(unavailable)} is no longer available. "
            "Please choose another seat."
        )

    return seats, ""


def hold_seats(booking, service_type, seats):
    """Mark previously locked seats as held by ``booking`` and record them."""
    model, _ = seat_model_for(service_type)
    if model is None or not seats:
        return Decimal("0.00")

    expiry = timezone.now() + timedelta(minutes=HOLD_MINUTES)
    seat_ids = [seat.pk for seat in seats]
    model.objects.filter(pk__in=seat_ids).update(
        status="held", hold_expires_at=expiry
    )
    BookingSeat.objects.bulk_create(
        [
            BookingSeat(
                booking=booking,
                seat_number=seat.seat_number,
                price=seat.surcharge,
                flight_seat_id=seat.pk if service_type == "flight" else None,
                bus_seat_id=seat.pk if service_type == "bus" else None,
            )
            for seat in seats
        ],
        ignore_conflicts=True,
    )
    return sum((seat.surcharge for seat in seats), Decimal("0.00"))


def booking_seat_rows(booking):
    rows = []
    for reservation in booking.seat_reservations.select_related(
        "flight_seat", "bus_seat"
    ).all():
        rows.append(reservation)
    return rows


def confirm_booking_seats(booking):
    """Convert held seats to booked after successful payment.

    Validation is completed for every seat before any row is updated so a
    partially-expired hold cannot be half-confirmed.
    """
    numbers = normalize_seat_numbers(booking.selected_seat_numbers)
    if not numbers:
        return True, ""

    reservations = list(
        booking.seat_reservations.select_related("flight_seat", "bus_seat")
    )
    if not reservations:
        return False, (
            "Your seat hold has expired. Please choose your seats again before "
            "completing payment."
        )

    now = timezone.now()
    locked = []
    for reservation in reservations:
        if reservation.flight_seat_id:
            model, seat_id = FlightSeat, reservation.flight_seat_id
        elif reservation.bus_seat_id:
            model, seat_id = BusSeat, reservation.bus_seat_id
        else:
            return False, "A seat reservation is incomplete. Please rebook."
        seat = model.objects.select_for_update().filter(pk=seat_id).first()
        if not seat or seat.status != "held":
            return False, (
                f"Seat {reservation.seat_number} is no longer held for this "
                "booking. Please choose your seats again."
            )
        if not seat.hold_expires_at or seat.hold_expires_at <= now:
            return False, (
                f"The hold for seat {reservation.seat_number} has expired. "
                "Please choose your seats again."
            )
        locked.append((model, seat))

    for model, seat in locked:
        model.objects.filter(pk=seat.pk).update(
            status="booked", hold_expires_at=None
        )
    return True, ""


def release_booking_seats(booking, statuses=("held", "booked")):
    """Release every seat owned by a failed or cancelled booking."""
    reservations = list(booking.seat_reservations.all())
    flight_ids = [r.flight_seat_id for r in reservations if r.flight_seat_id]
    bus_ids = [r.bus_seat_id for r in reservations if r.bus_seat_id]
    if flight_ids:
        FlightSeat.objects.filter(
            pk__in=flight_ids, status__in=statuses
        ).update(status="available", hold_expires_at=None)
    if bus_ids:
        BusSeat.objects.filter(
            pk__in=bus_ids, status__in=statuses
        ).update(status="available", hold_expires_at=None)
    booking.seat_reservations.all().delete()
    return len(flight_ids) + len(bus_ids)


def service_has_seat_inventory(service_type):
    return service_type in ("flight", "bus")


def seat_charge_for_numbers(service_type, service, seat_numbers):
    """Server-side price lookup; callers never trust a browser-supplied total."""
    model, field = seat_model_for(service_type)
    if model is None:
        return Decimal("0.00")
    rows = model.objects.filter(
        **{field: service.pk}, seat_number__in=seat_numbers
    )
    return sum((seat.surcharge for seat in rows), Decimal("0.00"))
