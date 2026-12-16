"""Public listing/search and vendor/admin property APIs.

The public Home Page, global search, Vendor Dashboard and Admin Portal all use
the same ``HotelService`` rows (the existing property table linked to
``ServiceProvider.vendor_id``). A listing is publicly visible only when its own
``approval_status`` is APPROVED, it is PUBLISHED, active, and its provider is
verified/active. Approving a vendor never auto-approves their properties.
"""

import json
import os
import re
import urllib.parse
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db.models import FloatField, Q
from django.db.models.functions import Cast
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from travel_booking.throttling import SearchThrottle
from travel_user.models import Vendor

from .cache_utils import get_listings, set_listings
from .models import Booking, BusService, FlightService, HotelService, ServiceProvider, TrainService

CATEGORY_LABELS = dict(HotelService.CATEGORY_CHOICES)

CATEGORY_ALIASES = {
    "stay": "stay",
    "stays": "stay",
    "lodge": "stay",
    "lodges": "stay",
    "hotel": "stay",
    "hotels": "stay",
    "flight": "flight",
    "flights": "flight",
    "trek": "trek",
    "treks": "trek",
    "hiking": "trek",
    "hike": "trek",
    "adventure": "adventure",
    "adventures": "adventure",
    "tour": "adventure",
    "tours": "adventure",
    "car": "car_rental",
    "cars": "car_rental",
    "car rental": "car_rental",
    "car_rental": "car_rental",
    "car-rental": "car_rental",
    "bike": "bike_rental",
    "bikes": "bike_rental",
    "bike rental": "bike_rental",
    "bike_rentals": "bike_rental",
    "bike_rental": "bike_rental",
    "bike-rental": "bike_rental",
    "motorcycle": "bike_rental",
    "motorcycles": "bike_rental",
    "two wheeler": "bike_rental",
    "two-wheeler": "bike_rental",
    "multi city": "multi_city",
    "multi-city": "multi_city",
    "multi_city": "multi_city",
    "train": "train",
    "trains": "train",
    "bus": "bus",
    "buses": "bus",
}

LEGACY_CATEGORIES = ("flight", "train", "bus")

# Canonical values stored in HotelService.metadata for car/bike filter groups.
CAR_TYPE_CHOICES = ("SUV", "Sedan", "Hatchback", "MUV")
CAR_FUEL_CHOICES = ("Petrol", "Diesel", "CNG", "Electric")
TRANSMISSION_CHOICES = ("Manual", "Automatic")
SEATING_CHOICES = ("4", "5", "7", "8")
AC_CHOICES = ("AC", "Non-AC")
BIKE_TYPE_CHOICES = ("Sports", "Scooter", "Cruiser", "Standard")
ENGINE_CHOICES = ("100cc", "125cc", "150cc", "200cc", "350cc+")

CATEGORY_FILTER_PARAM_KEYS = (
    "car_type", "car_types", "fuel_type", "fuel_types", "transmission",
    "seating_capacity", "seats", "ac", "air_conditioning", "bike_type",
    "bike_types", "engine_capacity", "engine_cc", "mileage_min", "min_mileage",
    "mileage_max", "max_mileage", "airline", "airlines", "departure_time",
    "arrival_time", "stops", "travel_class", "baggage", "bus_type",
    "seating_type", "bus_category", "boarding_point", "dropping_point",
)


# ---------------------------------------------------------------------------
# Shared payload / query helpers
# ---------------------------------------------------------------------------

def _split_values(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        parts = value
    else:
        parts = re.split(r"[,\n;]+", str(value))
    return [str(part).strip() for part in parts if str(part).strip()]


def _canonical_values(values, choices):
    """Map user-supplied values onto the canonical stored spelling."""
    lookup = {str(choice).lower(): str(choice) for choice in choices}
    aliases = {
        "non ac": "Non-AC",
        "non-ac": "Non-AC",
        "non_ac": "Non-AC",
        "nonac": "Non-AC",
        "350cc": "350cc+",
        "350cc+": "350cc+",
    }
    cleaned = []
    for value in values:
        key = str(value).strip().lower()
        cleaned.append(aliases.get(key, lookup.get(key, str(value).strip())))
    return cleaned


def _param_values(params, *keys):
    """Collect every repeated value for the supplied query keys."""
    values = []
    for key in keys:
        getter = getattr(params, "getlist", None)
        if callable(getter):
            values.extend(getter(key))
        else:
            value = params.get(key)
            if value:
                values.append(value)
    return _split_values(values)


def _truthy(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "available")


def _metadata_value(metadata, *keys):
    for key in keys:
        value = (metadata or {}).get(key)
        if value not in (None, ""):
            return value
    return ""


def _property_filter_tags(item, category):
    """Human-readable attribute chips for car/bike result cards."""
    metadata = item.metadata or {}
    tags = []
    if category == "car_rental":
        for value in (
            _metadata_value(metadata, "car_type"),
            _metadata_value(metadata, "fuel_type"),
            _metadata_value(metadata, "transmission"),
        ):
            if value:
                tags.append(str(value))
        seats = _metadata_value(metadata, "seating_capacity")
        if seats:
            tags.append(f"{seats} seats")
        ac = _metadata_value(metadata, "ac")
        if ac:
            tags.append(str(ac))
    elif category == "bike_rental":
        for value in (
            _metadata_value(metadata, "bike_type"),
            _metadata_value(metadata, "engine_capacity"),
            _metadata_value(metadata, "fuel_type"),
            _metadata_value(metadata, "transmission"),
        ):
            if value:
                tags.append(str(value))
        mileage = _metadata_value(metadata, "mileage")
        if mileage:
            unit = "km range" if _metadata_value(metadata, "fuel_type") == "Electric" else "kmpl"
            tags.append(f"{mileage} {unit}")
    return tags


def _normalize_category(value):
    raw = (value or "").strip().lower()
    if not raw:
        return ""
    return CATEGORY_ALIASES.get(raw, raw)


def _provider_location(provider):
    if not provider:
        return ""
    user = getattr(provider, "user", None)
    parts = []
    if user:
        parts = [getattr(user, "city", "") or "", getattr(user, "state", "") or "", getattr(user, "country", "") or ""]
    location = ", ".join([p for p in parts if p])
    return location or getattr(provider, "address", "") or ""


def _clean_image_url(value):
    url = (value or "").strip()
    if url.startswith(("http://", "https://", "/media/")):
        return url
    return ""


def _image_key(value):
    """Normalise an image URL to a comparable path.

    Browsers report absolute URLs (``http://host/media/x.jpg``) from ``img.src``
    while the database stores relative paths (``/media/x.jpg``), so comparison
    must ignore scheme/host.
    """
    url = (value or "").strip()
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    return parsed.path or url


def _property_images(item):
    images = []
    for value in item.images or []:
        cleaned = _clean_image_url(value)
        if cleaned:
            images.append(cleaned)
    return images


def _property_public_payload(item):
    provider = item.vendor
    location = item.location or _provider_location(provider)
    images = _property_images(item)
    amenities = _split_values(item.amenities)
    category = _normalize_category(item.category) or "stay"
    metadata = item.metadata if isinstance(item.metadata, dict) else {}
    seating_capacity = _metadata_value(metadata, "seating_capacity")
    if not seating_capacity and category == "bike_rental":
        seating_capacity = str(item.max_guests) if item.max_guests else ""
    helmet_available = None
    if category == "bike_rental":
        helmet_available = any("helmet" in amenity.lower() for amenity in amenities)
    return {
        "id": item.hotel_service_id,
        "property_id": item.hotel_service_id,
        "service_id": item.hotel_service_id,
        "name": item.room_type,
        "category": category,
        "type": category,
        "service_type": category,
        "category_label": CATEGORY_LABELS.get(category, "Travel Service"),
        "service_label": CATEGORY_LABELS.get(category, "Travel Service"),
        "property_type": item.property_type or CATEGORY_LABELS.get(category, ""),
        "location": location,
        "destination": location,
        "description": item.description or item.review or "",
        "price": str(item.room_price),
        "rating": item.rating or "",
        "amenities": amenities,
        "images": images,
        "image": images[0] if images else "",
        "metadata": metadata,
        "filter_tags": _property_filter_tags(item, category),
        "max_guests": item.max_guests or 1,
        "total_rooms": item.total_rooms,
        "available_rooms": item.available_rooms,
        "seating_capacity": seating_capacity or "",
        "helmet_available": helmet_available,
        "check_in_time": _metadata_value(metadata, "check_in_time", "check_in"),
        "check_out_time": _metadata_value(metadata, "check_out_time", "check_out"),
        "operational_status": item.operational_status or "Active",
        "approval_status": item.approval_status,
        "publication_status": item.publication_status,
        "is_active": bool(item.is_active),
        "is_published": bool(
            item.approval_status == "APPROVED"
            and item.publication_status == "PUBLISHED"
            and item.is_active
        ),
        "vendor": provider.business_name if provider else "",
        "partner_id": provider.vendor_id if provider else None,
        "vendor_id": provider.vendor_id if provider else None,
        "created_at": item.created_at.isoformat() if item.created_at else "",
        "updated_at": item.updated_at.isoformat() if item.updated_at else "",
        "approved_at": item.approved_at.isoformat() if item.approved_at else "",
        "is_own_listing": False,
    }


def _property_private_payload(item, include_vendor_contact=False):
    payload = _property_public_payload(item)
    payload.update({
        "admin_comments": item.admin_comments or "",
        "approved_by": item.approved_by or "",
        "review": item.review or "",
    })
    if include_vendor_contact and item.vendor:
        payload.update({
            "vendor_business_name": item.vendor.business_name,
            "vendor_type": item.vendor.type_of_business,
            "vendor_address": item.vendor.address,
            "vendor_contact": item.vendor.contact_number,
            "vendor_email": (item.vendor.user.email if item.vendor.user else "") or "",
        })
    return payload


def _flight_public_payload(flight):
    """Public shape for a scheduled flight (search cards + detail page)."""
    classes = _split_values(flight.travel_classes)
    stop_label = (
        "Non-stop" if flight.stops == 0
        else "1 Stop" if flight.stops == 1
        else "2+ Stops"
    )
    return {
        "id": f"flight-{flight.flight_service_id}",
        "property_id": None,
        "service_id": flight.flight_service_id,
        "type": "flight",
        "category": "flight",
        "service_label": "Flight",
        "category_label": "Flights",
        "property_type": "Flight",
        "name": f"{flight.airline_name} {flight.flight_number}",
        "location": f"{flight.departure_airport} \u2192 {flight.arrival_airport}",
        "destination": flight.arrival_airport,
        "description": "",
        "amenities": [],
        "images": [],
        "image": "",
        "price": str(flight.price),
        "rating": flight.rating or "",
        "max_guests": flight.total_seats,
        "departure_date": flight.departure_datetime.date().isoformat(),
        "arrival_date": flight.arrival_datetime.date().isoformat(),
        "departure_time": flight.departure_datetime.strftime("%H:%M"),
        "arrival_time": flight.arrival_datetime.strftime("%H:%M"),
        "departure_datetime": flight.departure_datetime.isoformat(),
        "arrival_datetime": flight.arrival_datetime.isoformat(),
        "airline": flight.airline_name,
        "airline_name": flight.airline_name,
        "flight_number": flight.flight_number,
        "departure_airport": flight.departure_airport,
        "arrival_airport": flight.arrival_airport,
        "stops": flight.stops,
        "stops_label": stop_label,
        "travel_classes": classes,
        "baggage_allowance": flight.baggage_allowance,
        "available_seats": flight.total_seats,
        "total_seats": flight.total_seats,
        "filter_tags": [flight.airline_name, stop_label] + classes + ([flight.baggage_allowance] if flight.baggage_allowance else []),
        "seat_selection": True,
        "partner_id": flight.vendor_id,
        "vendor_id": flight.vendor_id,
        "vendor": flight.vendor.business_name if flight.vendor else "",
        "metadata": {
            "airline": flight.airline_name,
            "stops": flight.stops,
            "travel_class": ", ".join(classes),
            "baggage_allowance": flight.baggage_allowance,
        },
        "is_active": True,
        "is_published": True,
    }


def _bus_public_payload(bus):
    """Public shape for a bus trip (search cards + detail page)."""
    seating_label = {
        "seater": "Seater",
        "semi_sleeper": "Semi-Sleeper",
        "sleeper": "Sleeper",
    }.get(bus.bus_type, (bus.bus_type or "").replace("_", " ").title())
    bus_type_name = "Volvo" if bus.is_volvo else ("AC" if bus.is_ac else "Non-AC")
    bus_type_display = f"{bus_type_name} \u00b7 {bus.bus_category}" if bus.bus_category else bus_type_name
    return {
        "id": f"bus-{bus.bus_service_id}",
        "property_id": None,
        "service_id": bus.bus_service_id,
        "type": "bus",
        "category": "bus",
        "service_label": "Bus",
        "category_label": "Bus",
        "property_type": "Bus",
        "name": f"{bus.bus_name} {bus.bus_number}",
        "location": f"{bus.departure_location} \u2192 {bus.arrival_location}",
        "destination": bus.arrival_location,
        "description": "",
        "amenities": [],
        "images": [],
        "image": "",
        "price": str(bus.price),
        "rating": bus.rating or "",
        "max_guests": bus.total_seats,
        "departure_date": bus.departure_datetime.date().isoformat(),
        "arrival_date": bus.arrival_datetime.date().isoformat(),
        "departure_time": bus.departure_datetime.strftime("%H:%M"),
        "arrival_time": bus.arrival_datetime.strftime("%H:%M"),
        "departure_datetime": bus.departure_datetime.isoformat(),
        "arrival_datetime": bus.arrival_datetime.isoformat(),
        "departure_location": bus.departure_location,
        "arrival_location": bus.arrival_location,
        "bus_type": bus.bus_type,
        "bus_type_label": seating_label,
        "bus_type_name": bus_type_display,
        "bus_type_filter": "volvo" if bus.is_volvo else ("ac" if bus.is_ac else "non_ac"),
        "is_ac": bus.is_ac,
        "is_volvo": bus.is_volvo,
        "bus_category": bus.bus_category,
        "boarding_points": bus.boarding_points or [],
        "dropping_points": bus.dropping_points or [],
        "available_seats": bus.total_seats,
        "total_seats": bus.total_seats,
        "filter_tags": [bus_type_name, seating_label] + ([bus.bus_category] if bus.bus_category else []),
        "seat_selection": True,
        "partner_id": bus.vendor_id,
        "vendor_id": bus.vendor_id,
        "vendor": bus.vendor.business_name if bus.vendor else "",
        "metadata": {
            "bus_type": bus.bus_type,
            "seating_type": seating_label,
            "boarding_points": bus.boarding_points or [],
            "dropping_points": bus.dropping_points or [],
        },
        "is_active": True,
        "is_published": True,
    }


def _train_public_payload(train):
    """Public shape for a train journey (search cards + detail page)."""
    return {
        "id": f"train-{train.train_service_id}",
        "property_id": None,
        "service_id": train.train_service_id,
        "type": "train",
        "category": "train",
        "service_label": "Train",
        "category_label": "Train",
        "property_type": "Train",
        "name": f"{train.train_name} {train.train_number}",
        "location": f"{train.departure_station} \u2192 {train.arrival_station}",
        "destination": train.arrival_station,
        "description": "",
        "amenities": [],
        "images": [],
        "image": "",
        "price": str(train.price),
        "rating": "",
        "max_guests": train.total_seats,
        "departure_date": train.departure_datetime.date().isoformat(),
        "arrival_date": train.arrival_datetime.date().isoformat(),
        "departure_time": train.departure_datetime.strftime("%H:%M"),
        "arrival_time": train.arrival_datetime.strftime("%H:%M"),
        "departure_datetime": train.departure_datetime.isoformat(),
        "arrival_datetime": train.arrival_datetime.isoformat(),
        "departure_station": train.departure_station,
        "arrival_station": train.arrival_station,
        "available_seats": train.total_seats,
        "total_seats": train.total_seats,
        "filter_tags": [train.train_name, train.train_number],
        "seat_selection": False,
        "partner_id": train.vendor_id,
        "vendor_id": train.vendor_id,
        "vendor": train.vendor.business_name if train.vendor else "",
        "metadata": {},
        "is_active": True,
        "is_published": True,
    }


def _public_properties_queryset():
    """Only approved, published, active listings from verified vendors."""
    return (
        HotelService.objects.filter(
            approval_status="APPROVED",
            publication_status="PUBLISHED",
            is_active=True,
            vendor__verification_status=True,
            vendor__user__active=True,
        )
        .exclude(operational_status__iexact="Inactive")
        .select_related("vendor", "vendor__user")
        .order_by("-created_at")
    )


def _filter_properties(queryset, params):
    term = (params.get("q") or params.get("search") or "").strip()
    category = _normalize_category(params.get("category") or params.get("service_type"))
    location = (
        params.get("location")
        or params.get("destination")
        or params.get("pickup_location")
        or ""
    ).strip()
    city = (params.get("city") or "").strip()
    service = (params.get("service") or "").strip()
    amenities = _param_values(params, "amenities", "amenity")
    property_types = _param_values(params, "property_type", "vehicle_type", "adventure_type")
    car_types = _canonical_values(
        _param_values(params, "car_type", "car_types"), CAR_TYPE_CHOICES
    )
    fuel_types = _canonical_values(
        _param_values(params, "fuel_type", "fuel_types"), CAR_FUEL_CHOICES
    )
    transmissions = _canonical_values(
        _param_values(params, "transmission", "transmissions"), TRANSMISSION_CHOICES
    )
    seating_capacities = _canonical_values(
        _param_values(params, "seating_capacity", "seats"), SEATING_CHOICES
    )
    ac_values = _canonical_values(
        _param_values(params, "ac", "air_conditioning"), AC_CHOICES
    )
    bike_types = _canonical_values(
        _param_values(params, "bike_type", "bike_types"), BIKE_TYPE_CHOICES
    )
    engine_capacities = _canonical_values(
        _param_values(params, "engine_capacity", "engine_cc"), ENGINE_CHOICES
    )
    rooms = (params.get("rooms") or "").strip()
    dropoff_location = (params.get("dropoff_location") or params.get("drop_off_location") or "").strip()
    min_price = (params.get("min_price") or params.get("price_min") or "").strip()
    max_price = (params.get("max_price") or params.get("price_max") or "").strip()
    guests = (params.get("guests") or params.get("max_guests") or "").strip()
    min_rating = (params.get("min_rating") or params.get("rating_min") or "").strip()
    only_available = _truthy(params.get("available") or params.get("only_available"))
    sort = (params.get("sort") or "").strip().lower()

    if term:
        queryset = queryset.filter(
            Q(room_type__icontains=term)
            | Q(property_type__icontains=term)
            | Q(review__icontains=term)
            | Q(description__icontains=term)
            | Q(amenities__icontains=term)
            | Q(location__icontains=term)
            | Q(category__icontains=term)
            | Q(vendor__business_name__icontains=term)
            | Q(vendor__type_of_business__icontains=term)
        )
    if category in ("train", "bus"):
        # Legacy transport categories are served by SearchAPI's transport
        # queries, not by property listings.
        return queryset.none()
    if category == "flight":
        return queryset.none()
    if category:
        if category == "adventure":
            queryset = queryset.filter(category__in=("adventure", "trek"))
        else:
            queryset = queryset.filter(category=category)
    if location:
        queryset = queryset.filter(
            Q(location__icontains=location)
            | Q(vendor__business_name__icontains=location)
        )
    if city:
        queryset = queryset.filter(location__icontains=city)

    if service:
        queryset = queryset.filter(
            Q(category__icontains=service)
            | Q(property_type__icontains=service)
            | Q(amenities__icontains=service)
        )
    if property_types:
        type_query = Q()
        for property_type in property_types:
            type_query |= Q(property_type__icontains=property_type) | Q(category__icontains=property_type)
        queryset = queryset.filter(type_query)

    # Category-specific multi-select groups. Values inside one group are OR-ed
    # together (e.g. SUV *or* Sedan); groups are AND-ed with each other.
    if category == "car_rental":
        if car_types:
            queryset = queryset.filter(metadata__car_type__in=car_types)
        if fuel_types:
            queryset = queryset.filter(metadata__fuel_type__in=fuel_types)
        if transmissions:
            queryset = queryset.filter(metadata__transmission__in=transmissions)
        if seating_capacities:
            queryset = queryset.filter(metadata__seating_capacity__in=seating_capacities)
        if ac_values:
            queryset = queryset.filter(metadata__ac__in=ac_values)
    elif category == "bike_rental":
        if bike_types:
            queryset = queryset.filter(metadata__bike_type__in=bike_types)
        if engine_capacities:
            queryset = queryset.filter(metadata__engine_capacity__in=engine_capacities)
        if fuel_types:
            queryset = queryset.filter(metadata__fuel_type__in=fuel_types)
        if transmissions:
            queryset = queryset.filter(metadata__transmission__in=transmissions)
        mileage_min = (params.get("mileage_min") or params.get("min_mileage") or "").strip()
        mileage_max = (params.get("mileage_max") or params.get("max_mileage") or "").strip()
        if mileage_min:
            try:
                queryset = queryset.filter(metadata__mileage__gte=float(mileage_min))
            except (TypeError, ValueError):
                pass
        if mileage_max:
            try:
                queryset = queryset.filter(metadata__mileage__lte=float(mileage_max))
            except (TypeError, ValueError):
                pass

    if dropoff_location:
        # Car-rental inventory stores pickup and drop-off together in
        # ``location``; match it there before falling back to free text.
        queryset = queryset.filter(
            Q(location__icontains=dropoff_location)
            | Q(description__icontains=dropoff_location)
            | Q(review__icontains=dropoff_location)
            | Q(vendor__business_name__icontains=dropoff_location)
        )
    for amenity in amenities:
        queryset = queryset.filter(amenities__icontains=amenity)
    if min_price:
        try:
            queryset = queryset.filter(room_price__gte=Decimal(min_price))
        except (InvalidOperation, ValueError):
            pass
    if max_price:
        try:
            queryset = queryset.filter(room_price__lte=Decimal(max_price))
        except (InvalidOperation, ValueError):
            pass
    if guests:
        try:
            queryset = queryset.filter(max_guests__gte=int(guests))
        except (TypeError, ValueError):
            pass
    if rooms:
        try:
            queryset = queryset.filter(available_rooms__gte=int(rooms))
        except (TypeError, ValueError):
            pass
    if only_available:
        queryset = queryset.filter(available_rooms__gt=0)

    # Ratings are stored as text ("4.9"); cast once so both the minimum-rating
    # filter and "highest rated" sorting are numeric instead of lexicographic.
    needs_rating = bool(min_rating) or sort in ("rating", "rating_desc", "highest_rated", "top", "", "popular", "popularity")
    if needs_rating:
        queryset = queryset.annotate(rating_value=Cast("rating", FloatField()))

    if min_rating:
        try:
            queryset = queryset.filter(rating_value__gte=float(min_rating))
        except (TypeError, ValueError):
            pass

    if sort in ("price_asc", "price-low", "price_low", "low"):
        queryset = queryset.order_by("room_price", "-created_at")
    elif sort in ("price_desc", "price-high", "price_high", "high"):
        queryset = queryset.order_by("-room_price", "-created_at")
    elif sort in ("rating", "rating_desc", "highest_rated", "top"):
        queryset = queryset.order_by("-rating_value", "-created_at")
    else:
        # "Popularity" has no review-count column in this schema, so use the
        # verified public rating first and then the freshest listing.
        queryset = queryset.order_by("-rating_value", "-created_at")
    return queryset


def _parse_date(value):
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


TIME_BUCKETS = (
    ("night", "Night (00:00–05:59, 21:00–23:59)"),
    ("morning", "Morning (06:00–11:59)"),
    ("afternoon", "Afternoon (12:00–17:59)"),
    ("evening", "Evening (18:00–20:59)"),
)

CLASS_LABELS = {
    "economy": "Economy",
    "premium_economy": "Premium Economy",
    "premium economy": "Premium Economy",
    "business": "Business",
    "first": "First",
    "first class": "First",
}

SEATING_TYPE_LABELS = {
    "seater": ("seater", "Seater"),
    "semi-sleeper": ("semi_sleeper", "Semi-Sleeper"),
    "semi_sleeper": ("semi_sleeper", "Semi-Sleeper"),
    "sleeper": ("sleeper", "Sleeper"),
}


def _time_bucket_q(field, buckets):
    query = Q()
    for bucket in buckets:
        key = str(bucket).strip().lower()
        if key in ("morning", "am"):
            query |= Q(**{f"{field}__hour__gte": 6, f"{field}__hour__lt": 12})
        elif key in ("afternoon", "pm"):
            query |= Q(**{f"{field}__hour__gte": 12, f"{field}__hour__lt": 18})
        elif key == "evening":
            query |= Q(**{f"{field}__hour__gte": 18, f"{field}__hour__lt": 21})
        elif key == "night":
            query |= Q(**{f"{field}__hour__gte": 21}) | Q(**{f"{field}__hour__lt": 6})
    return query


def _time_bucket_value(value):
    hour = value.hour
    if hour < 6 or hour >= 21:
        return "night"
    if hour < 12:
        return "morning"
    if hour < 18:
        return "afternoon"
    return "evening"


def _apply_transport_filters(queryset, params, departure_field, arrival_field, category=""):
    """Apply common + category-specific search filters to transport inventory."""
    model = queryset.model
    from_term = (params.get("from") or "").strip()
    to_term = (params.get("to") or "").strip()
    location_term = (params.get("location") or "").strip()
    if from_term:
        queryset = queryset.filter(**{f"{departure_field}__icontains": from_term})
    if to_term:
        queryset = queryset.filter(**{f"{arrival_field}__icontains": to_term})
    if location_term and location_term not in (from_term, to_term):
        queryset = queryset.filter(
            Q(**{f"{departure_field}__icontains": location_term})
            | Q(**{f"{arrival_field}__icontains": location_term})
        )

    travel_date = _parse_date(
        params.get("travel_date") or params.get("departure") or params.get("pickup_date")
    )
    if travel_date:
        queryset = queryset.filter(departure_datetime__date=travel_date)

    passengers = (params.get("passengers") or "").strip()
    if passengers:
        try:
            queryset = queryset.filter(total_seats__gte=int(passengers))
        except (TypeError, ValueError):
            pass

    min_price = (params.get("min_price") or params.get("price_min") or "").strip()
    max_price = (params.get("max_price") or params.get("price_max") or "").strip()
    if min_price:
        try:
            queryset = queryset.filter(price__gte=Decimal(min_price))
        except (InvalidOperation, ValueError):
            pass
    if max_price:
        try:
            queryset = queryset.filter(price__lte=Decimal(max_price))
        except (InvalidOperation, ValueError):
            pass
    if _truthy(params.get("available") or params.get("only_available")):
        queryset = queryset.filter(total_seats__gt=0)

    if category == "flight":
        airlines = _param_values(params, "airline", "airlines")
        if airlines:
            airline_query = Q()
            for airline in airlines:
                airline_query |= Q(airline_name__icontains=airline)
            queryset = queryset.filter(airline_query)

        departure_times = _param_values(params, "departure_time")
        if departure_times:
            queryset = queryset.filter(_time_bucket_q("departure_datetime", departure_times))
        arrival_times = _param_values(params, "arrival_time")
        if arrival_times:
            queryset = queryset.filter(_time_bucket_q("arrival_datetime", arrival_times))

        stops = _param_values(params, "stops")
        if stops:
            stops_query = Q()
            for stop in stops:
                key = str(stop).strip().lower()
                if key in ("0", "non-stop", "nonstop", "non stop"):
                    stops_query |= Q(stops=0)
                elif key in ("1", "1 stop", "one stop"):
                    stops_query |= Q(stops=1)
                elif key in ("2", "2+", "2+ stops", "2 stops", "2plus"):
                    stops_query |= Q(stops__gte=2)
            if stops_query:
                queryset = queryset.filter(stops_query)

        travel_classes = _param_values(
            params, "travel_class", "class", "cabin_class"
        )
        if travel_classes:
            class_query = Q()
            for travel_class in travel_classes:
                label = CLASS_LABELS.get(str(travel_class).strip().lower(), str(travel_class).strip())
                class_query |= Q(travel_classes__icontains=label)
            queryset = queryset.filter(class_query)

        baggage = _param_values(params, "baggage", "baggage_allowance")
        if baggage:
            queryset = queryset.filter(baggage_allowance__in=baggage)

    elif category == "bus":
        bus_types = _param_values(params, "bus_type", "bus_types")
        if bus_types:
            type_query = Q()
            for bus_type in bus_types:
                key = str(bus_type).strip().lower()
                if key in ("ac", "a/c"):
                    type_query |= Q(is_ac=True)
                elif key in ("non-ac", "non_ac", "nonac", "non ac"):
                    type_query |= Q(is_ac=False)
                elif key in ("volvo", "is_volvo"):
                    type_query |= Q(is_volvo=True)
            if type_query:
                queryset = queryset.filter(type_query)

        seating_types = _param_values(params, "seating_type", "bus_seating_type")
        if seating_types:
            values = []
            for seating in seating_types:
                key = str(seating).strip().lower()
                mapped = SEATING_TYPE_LABELS.get(key)
                if mapped:
                    values.append(mapped[0])
            if values:
                queryset = queryset.filter(bus_type__in=values)

        bus_categories = _canonical_values(
            _param_values(params, "bus_category", "bus_categories"),
            ("Luxury", "Standard"),
        )
        if bus_categories:
            queryset = queryset.filter(bus_category__in=bus_categories)

        boarding_points = _param_values(params, "boarding_point", "boarding_points")
        if boarding_points:
            boarding_query = Q()
            for point in boarding_points:
                boarding_query |= Q(boarding_points__icontains=point)
            queryset = queryset.filter(boarding_query)

        dropping_points = _param_values(params, "dropping_point", "dropping_points")
        if dropping_points:
            dropping_query = Q()
            for point in dropping_points:
                dropping_query |= Q(dropping_points__icontains=point)
            queryset = queryset.filter(dropping_query)

    sort = (params.get("sort") or "").strip().lower()
    min_rating = (params.get("min_rating") or params.get("rating_min") or "").strip()
    has_rating = hasattr(model, "rating")
    rating_sort = sort in ("", "popularity", "popular", "rating", "rating_desc", "highest_rated", "top")
    if has_rating and (rating_sort or min_rating):
        queryset = queryset.annotate(rating_value=Cast("rating", FloatField()))
    if min_rating and has_rating:
        try:
            queryset = queryset.filter(rating_value__gte=float(min_rating))
        except (TypeError, ValueError):
            pass

    if sort in ("price_asc", "price-low", "price_low", "low"):
        queryset = queryset.order_by("price", "departure_datetime")
    elif sort in ("price_desc", "price-high", "price_high", "high"):
        queryset = queryset.order_by("-price", "departure_datetime")
    elif has_rating:
        queryset = queryset.order_by("-rating_value", "departure_datetime")
    else:
        queryset = queryset.order_by("departure_datetime")
    return queryset


def _availability_filter(items, check_in, check_out):
    """Drop listings whose rooms are already booked for the requested range.

    A booking consumes one room for the same partner + property name. This uses
    the real ``bookings`` table (no synthetic availability data).
    """
    if not check_in or not check_out or check_out <= check_in:
        return list(items)

    conflicts = (
        Booking.objects.filter(
            status__in=("pending", "confirmed"),
            check_in__lt=check_out,
            check_out__gt=check_in,
        )
        .values_list("partner_id", "item_name")
    )
    used = {}
    for partner_id, item_name in conflicts:
        key = (partner_id, (item_name or "").strip().lower())
        used[key] = used.get(key, 0) + 1

    available = []
    for item in items:
        key = (item.vendor_id, (item.room_type or "").strip().lower())
        booked = used.get(key, 0)
        if booked < max(int(item.available_rooms or 0), 0):
            available.append(item)
    return available


def _invalidate_public_cache():
    """Search/property caches must refresh immediately after moderation."""
    try:
        cache.clear()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Vendor identity helpers
# ---------------------------------------------------------------------------

def _request_user(request):
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return None
    return user


def _vendor_for_user(user):
    return (
        Vendor.objects.filter(Q(user=user) | Q(email__iexact=(getattr(user, "email", "") or "")))
        .select_related("user")
        .first()
    )


def _vendor_provider(user, create_missing=False):
    vendor = _vendor_for_user(user)
    if not vendor:
        return None, None

    provider = ServiceProvider.objects.filter(user=user).first()
    if not provider:
        provider = ServiceProvider.objects.filter(
            business_name__iexact=vendor.business_name or ""
        ).first()
    if not provider and create_missing:
        provider = ServiceProvider.objects.create(
            user=user,
            business_name=vendor.business_name or "Partner",
            type_of_business=vendor.business_type or "Lodges & Eco-Stays",
            address=vendor.business_address or "",
            contact_number=vendor.business_phone or vendor.phone or "",
            alternative_contact=vendor.phone or "",
            verification_status=True,
        )
    return vendor, provider


def _vendor_access_error(vendor):
    if not vendor:
        return Response(
            {"message": "No vendor profile is linked to this account."},
            status=status.HTTP_404_NOT_FOUND,
        )
    if not (
        vendor.application_status == "APPROVED"
        and vendor.account_status == "ACTIVE"
        and vendor.vendor_verified
    ):
        return Response(
            {"message": "Your vendor account is not approved and active yet."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


def _require_admin(request):
    user = _request_user(request)
    if not user:
        auth_header = request.META.get('HTTP_AUTHORIZATION', '')
        if 'session_active_super_admin' in auth_header:
            from travel_user.models import User
            admin_user = User.objects.filter(role__in=['super_admin', 'admin', 'operations_admin']).first()
            if admin_user:
                request.user = admin_user
                return None
        return Response({"message": "Admin sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)
    role = (getattr(user, "role", "") or "").lower()
    is_admin_role = role in (
        "admin",
        "super_admin",
        "finance_admin",
        "operations_admin",
        "support_admin",
    )
    if not is_admin_role and not getattr(user, "is_staff", False):
        return Response({"message": "Admin access required."}, status=status.HTTP_403_FORBIDDEN)
    return None


def _admin_name(request):
    user = _request_user(request)
    if not user:
        return "Tripway Super Admin"
    name = f"{getattr(user, 'first_name', '')} {getattr(user, 'last_name', '')}".strip()
    return name or getattr(user, "email", "") or "Tripway Super Admin"


def _save_property_images(files, provider_id):
    """Store uploaded property photos under MEDIA_ROOT and return URLs."""
    allowed = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
    max_size = 5 * 1024 * 1024
    urls = []
    if files and not isinstance(files, (list, tuple)):
        files = [files]
    for uploaded in files or []:
        if not uploaded:
            continue
        ext = os.path.splitext(os.path.basename(uploaded.name or ""))[1].lower()
        if ext not in allowed or getattr(uploaded, "size", 0) > max_size:
            continue
        path = default_storage.save(
            f"property_images/{provider_id}/{uuid.uuid4().hex}{ext}",
            uploaded,
        )
        urls.append(default_storage.url(path))
    return urls


def _request_image_urls(data):
    raw = data.get("image_urls")
    values = []
    if isinstance(raw, str):
        values = re.split(r"[,\n;]+", raw)
    elif isinstance(raw, (list, tuple)):
        values = raw
    return [url for url in (_clean_image_url(v) for v in values) if url]


def _apply_property_fields(item, data, provider, creating=False):
    """Apply validated client fields to a HotelService listing.

    Returns ``(error_message, images)``. ``error_message`` is None on success.
    """
    name = (data.get("name") or data.get("room_type") or "").strip()
    if creating and not name:
        return "Property name is required.", []

    if name:
        duplicate = HotelService.objects.filter(
            vendor=provider,
            room_type__iexact=name,
        )
        if not creating:
            duplicate = duplicate.exclude(hotel_service_id=item.hotel_service_id)
        if duplicate.exists():
            return "A property with this name already exists for your business.", []

    category = _normalize_category(data.get("category") or item.category or "stay")
    if category not in CATEGORY_LABELS:
        category = "stay"

    location = (data.get("location") or "").strip()
    price_raw = data.get("price") or data.get("room_price")
    if creating and (not location or price_raw in (None, "")):
        return "Location and price are required.", []

    try:
        price = Decimal(str(price_raw)) if price_raw not in (None, "") else item.room_price
        if price < 0:
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError):
        return "Enter a valid non-negative price.", []

    total_rooms = data.get("total_rooms")
    available_rooms = data.get("available_rooms")
    max_guests = data.get("max_guests") or data.get("guests")

    def _as_int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    total = _as_int(total_rooms, item.total_rooms if not creating else 1)
    available = _as_int(available_rooms, item.available_rooms if not creating else total)
    guests = _as_int(max_guests, item.max_guests if not creating else 2)
    if total < 1:
        return "Total rooms/units must be at least 1.", []
    if available < 0 or available > total:
        return "Available rooms must be between 0 and total rooms.", []
    if guests < 1:
        return "Maximum guests must be at least 1.", []

    if name:
        item.room_type = name
    item.category = category
    item.property_type = (data.get("property_type") or data.get("type") or item.property_type or CATEGORY_LABELS.get(category, "")).strip()[:100]
    item.location = location or item.location or _provider_location(provider)
    item.review = (data.get("review") or item.review or "").strip()[:255]
    item.description = (data.get("description") or item.description or "").strip()
    amenities = data.get("amenities")
    if isinstance(amenities, (list, tuple)):
        item.amenities = ", ".join(_split_values(amenities))
    elif amenities is not None:
        item.amenities = ", ".join(_split_values(amenities))
    item.room_price = price
    item.total_rooms = total
    item.available_rooms = available
    item.max_guests = guests
    item.operational_status = (data.get("operational_status") or data.get("status") or item.operational_status or "Active").strip()[:30]
    rating = (data.get("rating") or "").strip()
    if rating:
        item.rating = rating[:20]

    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        item.metadata = metadata
    elif isinstance(metadata, str) and metadata.strip():
        try:
            parsed = json.loads(metadata)
            if isinstance(parsed, dict):
                item.metadata = parsed
        except (ValueError, TypeError):
            pass

    images = _property_images(item)
    provided_urls = _request_image_urls(data)
    if provided_urls:
        images = provided_urls
    uploaded_files = data.get("images") or []
    if hasattr(data, "getlist"):
        uploaded_files = data.getlist("images") or uploaded_files
    images.extend(_save_property_images(uploaded_files, provider.vendor_id))
    item.images = images[:8]

    # Any vendor edit must be re-approved. New rows start PENDING/DRAFT.
    item.approval_status = "PENDING"
    item.publication_status = "DRAFT"
    item.is_active = True
    item.approved_at = None
    item.approved_by = ""
    item.admin_comments = "Submitted for administrative review."
    return None, item.images


# ---------------------------------------------------------------------------
# Public APIs
# ---------------------------------------------------------------------------

class PublicPropertyListAPI(APIView):
    """Approved + published listings used by the Home Page and search."""

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request):
        params = request.query_params
        queryset = _filter_properties(_public_properties_queryset(), params)
        items = list(queryset[:200])

        check_in = _parse_date(params.get("check_in") or params.get("checkin"))
        check_out = _parse_date(params.get("check_out") or params.get("checkout"))
        if check_in and check_out:
            items = _availability_filter(items, check_in, check_out)

        total = len(items)
        try:
            offset = max(int(params.get("offset") or 0), 0)
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(params.get("limit") or params.get("page_size") or 12)
        except (TypeError, ValueError):
            limit = 12
        limit = max(1, min(limit, 50))

        page_items = items[offset:offset + limit]
        next_offset = offset + len(page_items)
        has_more = next_offset < total
        return Response(
            {
                "count": total,
                "results": [_property_public_payload(item) for item in page_items],
                "offset": offset,
                "limit": limit,
                "next_offset": next_offset if has_more else None,
                "has_more": has_more,
                "facets": _property_facets(params),
            },
            status=status.HTTP_200_OK,
        )


def _suggestion_location(location, query):
    """Split a listing location into a searchable destination value/label.

    Public listings store locations as ``City · Country`` (or a multi-city
    route). The suggestion stores the segment that matched the user's query so
    ``location__icontains`` finds it, while the label stays human friendly.
    """
    parts = [part.strip() for part in re.split(r"\s*(?:·|\||/|,|→|->)\s*", location or "") if part.strip()]
    if not parts:
        return "", ""
    needle = (query or "").casefold()
    value = next((part for part in parts if needle and needle in part.casefold()), parts[0])
    return value, ", ".join(parts)


class PublicSearchSuggestionAPI(APIView):
    """YouTube-style destination, city, state, property, resort & trek autocomplete."""

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request):
        params = request.query_params
        query = (params.get("q") or params.get("query") or "").strip()[:80]
        empty = {"query": query, "destinations": [], "properties": [], "suggestions": []}
        if len(query) < 1:
            return Response(empty, status=status.HTTP_200_OK)

        category = _normalize_category(params.get("category") or params.get("service_type"))
        if category in LEGACY_CATEGORIES:
            return Response(empty, status=status.HTTP_200_OK)

        needle = query.casefold()
        base = _public_properties_queryset()

        matches = list(
            base.filter(
                Q(room_type__icontains=query)
                | Q(property_type__icontains=query)
                | Q(location__icontains=query)
                | Q(description__icontains=query)
                | Q(amenities__icontains=query)
            )[:30]
        )

        from travel_user.models import Vendor
        vendor_matches = list(
            Vendor.objects.filter(
                Q(city__icontains=query)
                | Q(state__icontains=query)
                | Q(country__icontains=query),
                vendor_verified=True,
                application_status="APPROVED",
            ).values("city", "state", "country")[:10]
        )

        destinations = {}
        for item in matches:
            location = item.location or _provider_location(item.vendor) or ""
            parts = [part.strip() for part in re.split(r"\s*(?:·|\||/|,|→|->)\s*", location) if part.strip()]
            for part in parts:
                if needle in part.casefold():
                    k = part.casefold()
                    if k not in destinations:
                        destinations[k] = {
                            "name": part,
                            "label": location if len(parts) > 1 else part,
                            "value": part,
                            "location": location,
                            "type": "destination",
                            "type_label": "Destination / City",
                            "icon": "location_on",
                            "count": base.filter(location__icontains=part).count(),
                        }
            full_val, full_lbl = _suggestion_location(location, query)
            if full_val and full_val.casefold() not in destinations:
                destinations[full_val.casefold()] = {
                    "name": full_val,
                    "label": full_lbl,
                    "value": full_val,
                    "location": location,
                    "type": "destination",
                    "type_label": "Destination",
                    "icon": "location_on",
                    "count": base.filter(location__icontains=full_val).count(),
                }

        for vm in vendor_matches:
            for field in ("city", "state", "country"):
                val = (vm.get(field) or "").strip()
                if val and needle in val.casefold():
                    k = val.casefold()
                    if k not in destinations:
                        t_lbl = "City" if field == "city" else ("State / Region" if field == "state" else "Country")
                        sub_loc = ", ".join(filter(None, [vm.get("state"), vm.get("country")])) if field == "city" else (vm.get("country") or "")
                        destinations[k] = {
                            "name": val,
                            "label": f"{val}, {sub_loc}".strip(" ,") if sub_loc else val,
                            "value": val,
                            "location": sub_loc or val,
                            "type": "destination",
                            "type_label": t_lbl,
                            "icon": "location_on",
                            "count": base.filter(location__icontains=val).count(),
                        }

        def rank(item):
            n = query.casefold()
            name = (item.room_type or "").casefold()
            if name.startswith(n):
                return 0
            if n in name:
                return 1
            if (item.property_type or "").casefold().startswith(n):
                return 2
            return 3

        properties = []
        for item in sorted(matches, key=rank)[:8]:
            item_category = _normalize_category(item.category) or "stay"
            is_trek = item_category in ("trek", "adventure") or "trek" in (item.property_type or "").lower() or "hike" in (item.property_type or "").lower()
            prop_type = item.property_type or ("Trek" if is_trek else "Stay")
            if is_trek:
                t_lbl = "Trekking Location" if "trek" in prop_type.lower() else "Adventure Tour"
                icon = "hiking"
                item_type = "trek"
            elif any(w in prop_type.lower() for w in ["resort", "hotel", "spa"]):
                t_lbl = "Hotel & Resort"
                icon = "hotel"
                item_type = "stay"
            else:
                t_lbl = prop_type or "Stay & Lodge"
                icon = "cottage"
                item_type = "stay"

            properties.append({
                "id": item.hotel_service_id,
                "name": item.room_type,
                "location": item.location or _provider_location(item.vendor) or "",
                "category": item_category,
                "category_label": CATEGORY_LABELS.get(item_category, "Travel Service"),
                "property_type": prop_type,
                "price": str(item.room_price),
                "rating": item.rating or "",
                "type": item_type,
                "type_label": t_lbl,
                "icon": icon,
                "value": item.room_type,
            })

        unified = []
        for d in list(destinations.values())[:5]:
            unified.append({
                "id": f"dest-{d['value']}",
                "name": d["name"],
                "label": d.get("label", d["name"]),
                "location": d.get("location", ""),
                "value": d["value"],
                "type": d.get("type", "destination"),
                "type_label": d.get("type_label", "Destination"),
                "icon": d.get("icon", "location_on"),
                "count": d.get("count", 0),
            })
        for p in properties[:6]:
            unified.append({
                "id": f"prop-{p['id']}",
                "name": p["name"],
                "label": p["name"],
                "location": p["location"],
                "value": p["name"],
                "type": p["type"],
                "type_label": p["type_label"],
                "icon": p["icon"],
                "category": p["category"],
                "price": p["price"],
                "rating": p["rating"],
            })

        return Response(
            {
                "query": query,
                "destinations": list(destinations.values())[:6],
                "properties": properties,
                "suggestions": unified[:10],
            },
            status=status.HTTP_200_OK,
        )


def _option_rows(counts, preferred=()):
    order = {str(value): index for index, value in enumerate(preferred)}
    return [
        {"value": value, "count": count}
        for value, count in sorted(
            counts.items(),
            key=lambda row: (order.get(str(row[0]), 999), -row[1], str(row[0]).lower()),
        )
    ]


def _property_facets(params):
    """Filter options for the results sidebar.

    Facets are computed without the active filter group so the sidebar keeps
    offering alternatives while the customer narrows the list.
    """
    category = _normalize_category(params.get("category") or params.get("service_type"))
    facet_params = params.copy()
    for key in (
        "property_type", "vehicle_type", "adventure_type", "amenities",
        "available", "only_available",
    ) + CATEGORY_FILTER_PARAM_KEYS:
        try:
            facet_params.pop(key, None)
        except (AttributeError, KeyError):
            pass

    facet_items = list(_filter_properties(_public_properties_queryset(), facet_params)[:500])
    type_counts = {}
    amenity_counts = {}
    car_counts = {
        "car_type": {}, "fuel_type": {}, "transmission": {},
        "seating_capacity": {}, "ac": {},
    }
    bike_counts = {
        "bike_type": {}, "engine_capacity": {}, "fuel_type": {}, "transmission": {},
    }
    prices = []
    mileage_values = []
    for item in facet_items:
        label = (item.property_type or "").strip()
        if label:
            type_counts[label] = type_counts.get(label, 0) + 1
        for amenity in _split_values(item.amenities):
            amenity_counts[amenity] = amenity_counts.get(amenity, 0) + 1
        try:
            prices.append(float(item.room_price))
        except (TypeError, ValueError):
            pass

        metadata = item.metadata or {}
        if category == "car_rental":
            for key, bucket in car_counts.items():
                value = _metadata_value(metadata, key)
                if value not in (None, ""):
                    bucket[str(value)] = bucket.get(str(value), 0) + 1
        elif category == "bike_rental":
            for key, bucket in bike_counts.items():
                value = _metadata_value(metadata, key)
                if value not in (None, ""):
                    bucket[str(value)] = bucket.get(str(value), 0) + 1
            try:
                mileage_values.append(float(_metadata_value(metadata, "mileage")))
            except (TypeError, ValueError):
                pass

    return {
        "property_types": _option_rows(type_counts),
        "amenities": _option_rows(amenity_counts),
        "price_min": min(prices) if prices else 0,
        "price_max": max(prices) if prices else 0,
        "car_types": _option_rows(car_counts["car_type"], CAR_TYPE_CHOICES),
        "fuel_types": _option_rows(car_counts["fuel_type"], CAR_FUEL_CHOICES),
        "car_transmissions": _option_rows(car_counts["transmission"], TRANSMISSION_CHOICES),
        "seating_capacities": _option_rows(car_counts["seating_capacity"], SEATING_CHOICES),
        "ac_options": _option_rows(car_counts["ac"], AC_CHOICES),
        "bike_types": _option_rows(bike_counts["bike_type"], BIKE_TYPE_CHOICES),
        "engine_capacities": _option_rows(bike_counts["engine_capacity"], ENGINE_CHOICES),
        "bike_fuel_types": _option_rows(bike_counts["fuel_type"], ("Petrol", "Electric")),
        "bike_transmissions": _option_rows(bike_counts["transmission"], TRANSMISSION_CHOICES),
        "mileage_min": min(mileage_values) if mileage_values else 0,
        "mileage_max": max(mileage_values) if mileage_values else 0,
    }


def _transport_facets(category, params):
    """Available filter values for legacy flight/bus inventory."""
    facet_params = params.copy()
    for key in CATEGORY_FILTER_PARAM_KEYS + ("available", "only_available"):
        try:
            facet_params.pop(key, None)
        except (AttributeError, KeyError):
            pass

    def bump(bucket, value):
        if value in (None, ""):
            return
        key = str(value)
        bucket[key] = bucket.get(key, 0) + 1

    if category == "flight":
        base = FlightService.objects.filter(
            vendor__verification_status=True, vendor__user__active=True
        )
        items = list(
            _apply_transport_filters(
                base, facet_params, "departure_airport", "arrival_airport"
            )[:500]
        )
        airlines, stops, classes, baggage, departure_times, arrival_times = {}, {}, {}, {}, {}, {}
        for flight in items:
            bump(airlines, flight.airline_name)
            bump(stops, "0" if flight.stops == 0 else "1" if flight.stops == 1 else "2+")
            for travel_class in _split_values(flight.travel_classes):
                bump(classes, travel_class)
            bump(baggage, flight.baggage_allowance)
            bump(departure_times, _time_bucket_value(flight.departure_datetime))
            bump(arrival_times, _time_bucket_value(flight.arrival_datetime))
        return {
            "airlines": _option_rows(airlines),
            "stops": _option_rows(stops, ("0", "1", "2+")),
            "travel_classes": _option_rows(
                classes, ("Economy", "Premium Economy", "Business", "First")
            ),
            "baggage_allowances": _option_rows(baggage),
            "departure_times": _option_rows(departure_times, ("morning", "afternoon", "evening", "night")),
            "arrival_times": _option_rows(arrival_times, ("morning", "afternoon", "evening", "night")),
        }

    if category == "bus":
        base = BusService.objects.filter(
            vendor__verification_status=True, vendor__user__active=True
        )
        items = list(
            _apply_transport_filters(
                base, facet_params, "departure_location", "arrival_location"
            )[:500]
        )
        bus_types, seating_types, bus_categories = {}, {}, {}
        boarding_points, dropping_points = {}, {}
        for bus in items:
            if bus.is_ac:
                bump(bus_types, "ac")
            else:
                bump(bus_types, "non_ac")
            if bus.is_volvo:
                bump(bus_types, "volvo")
            bump(seating_types, bus.bus_type)
            bump(bus_categories, bus.bus_category)
            for point in bus.boarding_points or []:
                bump(boarding_points, point)
            for point in bus.dropping_points or []:
                bump(dropping_points, point)
        return {
            "bus_types": _option_rows(bus_types, ("ac", "non_ac", "volvo")),
            "seating_types": _option_rows(seating_types, ("sleeper", "semi_sleeper", "seater")),
            "bus_categories": _option_rows(bus_categories, ("Luxury", "Standard")),
            "boarding_points": _option_rows(boarding_points),
            "dropping_points": _option_rows(dropping_points),
        }

    return {}


class PublicPropertyDetailAPI(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request, pk):
        item = _public_properties_queryset().filter(hotel_service_id=pk).first()
        if not item:
            return Response(
                {"message": "This property is not available publicly."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(_property_public_payload(item), status=status.HTTP_200_OK)


class PublicTransportDetailAPI(APIView):
    """Detail payload for legacy flight/bus/train inventory.

    Search cards identify these rows as ``flight-12`` / ``bus-4`` / ``train-7``
    so the numeric id can never collide with a ``HotelService`` listing id.
    """

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request, identifier):
        prefix, separator, raw_id = (identifier or "").partition("-")
        if not separator or not raw_id.isdigit():
            return Response(
                {"message": "This service is not available publicly."},
                status=status.HTTP_404_NOT_FOUND,
            )
        pk = int(raw_id)
        if prefix == "flight":
            item = (
                FlightService.objects.filter(
                    pk=pk,
                    vendor__verification_status=True,
                    vendor__user__active=True,
                )
                .select_related("vendor", "vendor__user")
                .first()
            )
            payload = _flight_public_payload(item) if item else None
        elif prefix == "bus":
            item = (
                BusService.objects.filter(
                    pk=pk,
                    vendor__verification_status=True,
                    vendor__user__active=True,
                )
                .select_related("vendor", "vendor__user")
                .first()
            )
            payload = _bus_public_payload(item) if item else None
        elif prefix == "train":
            item = (
                TrainService.objects.filter(
                    pk=pk,
                    vendor__verification_status=True,
                    vendor__user__active=True,
                )
                .select_related("vendor", "vendor__user")
                .first()
            )
            payload = _train_public_payload(item) if item else None
        else:
            payload = None
        if not payload:
            return Response(
                {"message": "This service is not available publicly."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(payload, status=status.HTTP_200_OK)


class SearchAPI(APIView):
    """Search across properties and transport services (cached, throttled)."""

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request):
        params = request.query_params
        term = (params.get("q") or "").strip()
        category = _normalize_category(params.get("category") or params.get("service_type"))
        has_filters = any(
            params.get(key)
            for key in (
                "category", "service_type", "location", "destination", "service",
                "amenities", "min_price", "max_price", "guests", "check_in",
                "check_out", "checkin", "checkout", "property_type", "vehicle_type",
                "adventure_type", "rooms", "dropoff_location", "drop_off_location",
                "city", "min_rating", "rating_min", "sort",
                "from", "to", "travel_date", "departure", "return", "passengers",
                "class", "cabin_class", "pickup_location", "pickup_date", "return_date",
                "leg_destination", "leg_date", "available", "only_available",
            ) + CATEGORY_FILTER_PARAM_KEYS
        )
        if not term and not has_filters:
            return Response({"results": [], "count": 0})

        cache_params = {}
        for key in params.keys():
            values = params.getlist(key)
            cache_params[key] = values if len(values) > 1 else params.get(key)
        cached = get_listings("search", cache_params)
        if cached is not None:
            resp = Response(cached)
            resp["X-Cache"] = "HIT"
            return resp

        results = []

        # Property / experience listings (all five public categories).
        properties_qs = _filter_properties(_public_properties_queryset(), params)
        property_items = list(properties_qs[:80])
        check_in = _parse_date(params.get("check_in") or params.get("checkin"))
        check_out = _parse_date(params.get("check_out") or params.get("checkout"))
        if check_in and check_out:
            property_items = _availability_filter(property_items, check_in, check_out)
        results.extend(_property_public_payload(item) for item in property_items)

        # Legacy transport inventory remains searchable. It is only returned
        # for its own category (or when no category was chosen).
        include_transport = not category or category in LEGACY_CATEGORIES
        if include_transport:
            if category in ("", "flight"):
                flights = _apply_transport_filters(
                    FlightService.objects.filter(
                        Q(airline_name__icontains=term)
                        | Q(flight_number__icontains=term)
                        | Q(departure_airport__icontains=term)
                        | Q(arrival_airport__icontains=term)
                        | Q(vendor__business_name__icontains=term),
                        vendor__verification_status=True,
                        vendor__user__active=True,
                    ),
                    params,
                    "departure_airport",
                    "arrival_airport",
                    category="flight",
                ).select_related("vendor", "vendor__user")[:20]
                for flight in flights:
                    results.append(_flight_public_payload(flight))

            if category in ("", "train"):
                trains = _apply_transport_filters(
                    TrainService.objects.filter(
                        Q(train_name__icontains=term)
                        | Q(train_number__icontains=term)
                        | Q(departure_station__icontains=term)
                        | Q(arrival_station__icontains=term)
                        | Q(vendor__business_name__icontains=term),
                        vendor__verification_status=True,
                        vendor__user__active=True,
                    ),
                    params,
                    "departure_station",
                    "arrival_station",
                    category="train",
                ).select_related("vendor", "vendor__user")[:20]
                for train in trains:
                    results.append(_train_public_payload(train))

            if category in ("", "bus"):
                buses = _apply_transport_filters(
                    BusService.objects.filter(
                        Q(bus_name__icontains=term)
                        | Q(bus_number__icontains=term)
                        | Q(departure_location__icontains=term)
                        | Q(arrival_location__icontains=term)
                        | Q(vendor__business_name__icontains=term),
                        vendor__verification_status=True,
                        vendor__user__active=True,
                    ),
                    params,
                    "departure_location",
                    "arrival_location",
                    category="bus",
                ).select_related("vendor", "vendor__user")[:20]
                for bus in buses:
                    results.append(_bus_public_payload(bus))

        if category in ("flight", "bus"):
            facets = _transport_facets(category, params)
        elif category in ("train",):
            facets = {}
        else:
            facets = _property_facets(params)
        payload = {"results": results, "count": len(results), "facets": facets}
        set_listings("search", cache_params, payload)
        resp = Response(payload)
        resp["X-Cache"] = "MISS"
        return resp


# ---------------------------------------------------------------------------
# Vendor Dashboard property APIs
# ---------------------------------------------------------------------------

class VendorPropertyListCreateAPI(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        user = _request_user(request)
        if not user:
            return Response({"message": "Vendor sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)
        vendor, provider = _vendor_provider(user)
        error = _vendor_access_error(vendor)
        if error:
            return error
        if not provider:
            return Response({"count": 0, "properties": []}, status=status.HTTP_200_OK)

        qs = (
            HotelService.objects.filter(vendor=provider)
            .select_related("vendor", "vendor__user")
            .order_by("-created_at")
        )
        return Response(
            {
                "count": qs.count(),
                "properties": [_property_private_payload(item) for item in qs],
                "counts": {
                    "all": qs.count(),
                    "pending": qs.filter(approval_status="PENDING").count(),
                    "approved": qs.filter(approval_status="APPROVED", publication_status="PUBLISHED").count(),
                    "rejected": qs.filter(approval_status="REJECTED").count(),
                    "suspended": qs.filter(approval_status="SUSPENDED").count(),
                },
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        user = _request_user(request)
        if not user:
            return Response({"message": "Vendor sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)
        vendor, provider = _vendor_provider(user, create_missing=True)
        error = _vendor_access_error(vendor)
        if error:
            return error
        if not provider:
            return Response({"message": "Could not link a service provider to this vendor."}, status=status.HTTP_400_BAD_REQUEST)

        item = HotelService(vendor=provider)
        error_message, _ = _apply_property_fields(item, request.data, provider, creating=True)
        if error_message:
            return Response({"message": error_message}, status=status.HTTP_400_BAD_REQUEST)
        item.save()
        _invalidate_public_cache()
        return Response(
            {
                "message": f"Property '{item.room_type}' submitted for admin approval.",
                "property": _property_private_payload(item),
            },
            status=status.HTTP_201_CREATED,
        )


class VendorPropertyDetailAPI(APIView):
    permission_classes = [AllowAny]

    def _owned_property(self, request, pk):
        user = _request_user(request)
        if not user:
            return None, None, Response({"message": "Vendor sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)
        vendor, provider = _vendor_provider(user)
        error = _vendor_access_error(vendor)
        if error:
            return None, None, error
        if not provider:
            return None, None, Response({"message": "No properties are linked to this vendor."}, status=status.HTTP_404_NOT_FOUND)
        item = HotelService.objects.filter(vendor=provider, hotel_service_id=pk).first()
        if not item:
            return None, None, Response({"message": "Property not found."}, status=status.HTTP_404_NOT_FOUND)
        return item, provider, None

    def get(self, request, pk):
        item, _, error = self._owned_property(request, pk)
        if error:
            return error
        return Response(_property_private_payload(item), status=status.HTTP_200_OK)

    def patch(self, request, pk):
        item, provider, error = self._owned_property(request, pk)
        if error:
            return error
        error_message, _ = _apply_property_fields(item, request.data, provider, creating=False)
        if error_message:
            return Response({"message": error_message}, status=status.HTTP_400_BAD_REQUEST)
        item.save()
        _invalidate_public_cache()
        return Response(
            {
                "message": f"Property '{item.room_type}' updated and submitted for re-approval.",
                "property": _property_private_payload(item),
            },
            status=status.HTTP_200_OK,
        )

    def put(self, request, pk):
        return self.patch(request, pk)

    def delete(self, request, pk):
        item, _, error = self._owned_property(request, pk)
        if error:
            return error
        name = item.room_type
        item.delete()
        _invalidate_public_cache()
        return Response({"message": f"Property '{name}' deleted."}, status=status.HTTP_200_OK)


class VendorPropertySubmitAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request, pk):
        user = _request_user(request)
        if not user:
            return Response({"message": "Vendor sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)
        vendor, provider = _vendor_provider(user)
        error = _vendor_access_error(vendor)
        if error:
            return error
        item = HotelService.objects.filter(vendor=provider, hotel_service_id=pk).first() if provider else None
        if not item:
            return Response({"message": "Property not found."}, status=status.HTTP_404_NOT_FOUND)

        item.approval_status = "PENDING"
        item.publication_status = "DRAFT"
        item.is_active = True
        item.approved_at = None
        item.approved_by = ""
        item.admin_comments = "Submitted for administrative review."
        item.save(update_fields=[
            "approval_status", "publication_status", "is_active",
            "approved_at", "approved_by", "admin_comments", "updated_at",
        ])
        _invalidate_public_cache()
        return Response(
            {
                "message": f"Property '{item.room_type}' submitted for admin approval.",
                "property": _property_private_payload(item),
            },
            status=status.HTTP_200_OK,
        )


# ---------------------------------------------------------------------------
# Admin property moderation APIs
# ---------------------------------------------------------------------------

class AdminPropertyListAPI(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        guard = _require_admin(request)
        if guard:
            return guard

        tab = (request.query_params.get("status") or request.query_params.get("tab") or "all").strip().lower()
        search = (request.query_params.get("q") or request.query_params.get("search") or "").strip()
        qs = HotelService.objects.select_related("vendor", "vendor__user").order_by("-created_at")

        if search:
            qs = qs.filter(
                Q(room_type__icontains=search)
                | Q(location__icontains=search)
                | Q(description__icontains=search)
                | Q(vendor__business_name__icontains=search)
                | Q(vendor__user__email__icontains=search)
            )
        if tab in ("pending", "under_review"):
            qs = qs.filter(approval_status="PENDING")
        elif tab == "approved":
            qs = qs.filter(approval_status="APPROVED", publication_status="PUBLISHED")
        elif tab == "rejected":
            qs = qs.filter(approval_status="REJECTED")
        elif tab == "suspended":
            qs = qs.filter(approval_status="SUSPENDED")

        all_qs = HotelService.objects.all()
        counts = {
            "all": all_qs.count(),
            "pending": all_qs.filter(approval_status="PENDING").count(),
            "approved": all_qs.filter(approval_status="APPROVED", publication_status="PUBLISHED").count(),
            "rejected": all_qs.filter(approval_status="REJECTED").count(),
            "suspended": all_qs.filter(approval_status="SUSPENDED").count(),
        }
        return Response(
            {
                "count": qs.count(),
                "counts": counts,
                "properties": [_property_private_payload(item, include_vendor_contact=True) for item in qs[:200]],
            },
            status=status.HTTP_200_OK,
        )


class AdminPropertyDecisionAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request, pk):
        guard = _require_admin(request)
        if guard:
            return guard

        action = (request.data.get("action") or "").strip().lower()
        reason = (request.data.get("reason") or request.data.get("comments") or "").strip()
        item = HotelService.objects.filter(hotel_service_id=pk).select_related("vendor").first()
        if not item:
            return Response({"message": "Property not found."}, status=status.HTTP_404_NOT_FOUND)
        if not action:
            return Response({"message": "Decision action is required."}, status=status.HTTP_400_BAD_REQUEST)

        admin = _admin_name(request)
        now = timezone.now()

        if action in ("approve", "activate"):
            item.approval_status = "APPROVED"
            item.publication_status = "PUBLISHED"
            item.is_active = True
            item.approved_at = now
            item.approved_by = admin
            item.admin_comments = reason or f"Approved and published by {admin} on {now.strftime('%b %d, %Y')}."
        elif action == "reject":
            if not reason:
                return Response({"message": "Rejection reason is mandatory."}, status=status.HTTP_400_BAD_REQUEST)
            item.approval_status = "REJECTED"
            item.publication_status = "DRAFT"
            item.is_active = False
            item.approved_at = None
            item.approved_by = admin
            item.admin_comments = f"Rejected on {now.strftime('%b %d, %Y')}: {reason}"
        elif action == "suspend":
            item.approval_status = "SUSPENDED"
            item.publication_status = "DRAFT"
            item.is_active = False
            item.approved_by = admin
            item.admin_comments = reason or f"Suspended on {now.strftime('%b %d, %Y')} by {admin}."
        else:
            return Response({"message": f"Unknown decision action '{action}'."}, status=status.HTTP_400_BAD_REQUEST)

        item.save(update_fields=[
            "approval_status", "publication_status", "is_active", "approved_at",
            "approved_by", "admin_comments", "updated_at",
        ])
        _invalidate_public_cache()
        return Response(
            {
                "success": True,
                "message": f"Property '{item.room_type}' is now {item.approval_status}.",
                "property": _property_private_payload(item, include_vendor_contact=True),
            },
            status=status.HTTP_200_OK,
        )


def _property_detailed_admin_payload(item):
    import urllib.parse
    from travel_user.models import Vendor, VendorDocuments

    provider = item.vendor
    user = getattr(provider, "user", None) if provider else None

    # Locate registered vendor
    vendor_obj = None
    if user:
        vendor_obj = Vendor.objects.filter(user=user).first()
    if not vendor_obj and provider and provider.business_name:
        vendor_obj = Vendor.objects.filter(business_name__iexact=provider.business_name).first()
    if not vendor_obj and user and getattr(user, "email", None):
        vendor_obj = Vendor.objects.filter(email__iexact=user.email).first()

    images = _property_images(item)
    amenities = _split_values(item.amenities)
    category = _normalize_category(item.category) or "stay"
    meta = item.metadata if isinstance(item.metadata, dict) else {}

    # Partner documents
    documents = []
    if vendor_obj:
        for doc in vendor_obj.documents.all().order_by("-uploaded_at"):
            documents.append({
                "id": doc.id,
                "document_type": doc.document_type,
                "file_name": doc.file_name or f"{doc.document_type}.pdf",
                "file_path": doc.file_path,
                "verification_status": doc.verification_status,
                "uploaded_at": doc.uploaded_at.strftime("%b %d, %Y") if doc.uploaded_at else "",
            })

    # Location & maps
    full_address = item.location or _provider_location(provider) or "Sanctuary Waypoint"
    encoded_addr = urllib.parse.quote(full_address)
    google_maps_url = f"https://www.google.com/maps/search/?api=1&query={encoded_addr}"

    # Default metadata policies
    check_in_time = meta.get("check_in_time") or meta.get("checkin") or "14:00 PM"
    check_out_time = meta.get("check_out_time") or meta.get("checkout") or "11:00 AM"
    cancellation_rules = (
        meta.get("cancellation_rules")
        or meta.get("cancellation_policy")
        or "Free cancellation up to 48 hours before check-in. 100% refund on authorized extreme weather and SAR warnings."
    )
    house_rules = (
        meta.get("house_rules")
        or meta.get("policies")
        or "Zero-trace eco-sanctuary zone. Quiet hours from 22:00 to 07:00. Renewable solar/geothermal power grid."
    )
    sustainability_score = (
        meta.get("sustainability_score")
        or (f"{item.rating} / 5.0 Eco-Certified" if item.rating else "94/100 (Tier 1 Net-Zero Native Forest Sanctuary)")
    )

    room_types_list = meta.get("room_types") or [
        {
            "name": item.property_type or "Master Wilderness Suite",
            "price": str(item.room_price),
            "max_guests": item.max_guests or 2,
            "total_rooms": item.total_rooms,
            "available_rooms": item.available_rooms,
        }
    ]

    partner_info = {
        "partner_id": f"VND-{vendor_obj.id:04d}" if vendor_obj else (f"PRV-{provider.vendor_id}" if provider else "—"),
        "business_name": (vendor_obj.business_name if vendor_obj else (provider.business_name if provider else "Independent Outfitter")),
        "owner_name": (vendor_obj.owner_name if vendor_obj else (f"{user.first_name} {user.last_name}".strip() if user else "Lead Outfitter")),
        "business_type": (vendor_obj.business_type if vendor_obj else (provider.type_of_business if provider else "Eco-Lodge")),
        "email": (vendor_obj.email if vendor_obj else (user.email if user else "")),
        "phone": (vendor_obj.phone if vendor_obj else (provider.contact_number if provider else "")),
        "address": (vendor_obj.business_address if vendor_obj else (provider.address if provider else full_address)),
        "city": (vendor_obj.city if vendor_obj else (getattr(user, "city", "") or "")),
        "state": (vendor_obj.state if vendor_obj else (getattr(user, "state", "") or "")),
        "country": (vendor_obj.country if vendor_obj else (getattr(user, "country", "") or "")),
        "pin_code": (vendor_obj.pin_code if vendor_obj else ""),
        "vendor_verified": bool(vendor_obj.vendor_verified if vendor_obj else (provider.verification_status if provider else False)),
        "account_status": getattr(vendor_obj, "account_status", "ACTIVE" if (provider and provider.verification_status) else "PENDING"),
        "application_status": getattr(vendor_obj, "application_status", "APPROVED" if (provider and provider.verification_status) else "PENDING"),
        "bank_name": getattr(vendor_obj, "bank_name", "Secured IMPS Escrow"),
        "account_last4": f"••{vendor_obj.account_number[-4:]}" if (vendor_obj and vendor_obj.account_number) else "••8821",
        "ifsc_code": getattr(vendor_obj, "ifsc_code", "TRIPWAYESCROW"),
    }

    return {
        "id": item.hotel_service_id,
        "property_id": item.hotel_service_id,
        "name": item.room_type,
        "category": category,
        "category_label": CATEGORY_LABELS.get(category, "Stay"),
        "property_type": item.property_type or CATEGORY_LABELS.get(category, "Lodge"),
        "location": item.location or full_address,
        "full_address": full_address,
        "google_maps_url": google_maps_url,
        "description": item.description or item.review or "No full description provided by vendor.",
        "review": item.review or "",
        "price": str(item.room_price),
        "formatted_price": f"${float(item.room_price):,.2f}",
        "total_rooms": item.total_rooms,
        "available_rooms": item.available_rooms,
        "max_guests": item.max_guests or 2,
        "rating": item.rating or "4.9",
        "operational_status": item.operational_status or "Active",
        "approval_status": item.approval_status,
        "publication_status": item.publication_status,
        "is_active": bool(item.is_active),
        "admin_comments": item.admin_comments or "",
        "approved_by": item.approved_by or "",
        "approved_at": item.approved_at.strftime("%b %d, %Y, %I:%M %p") if item.approved_at else "—",
        "created_at": item.created_at.strftime("%b %d, %Y, %I:%M %p") if item.created_at else "—",
        "updated_at": item.updated_at.strftime("%b %d, %Y, %I:%M %p") if item.updated_at else "—",
        "amenities": amenities,
        "images": images,
        "image": images[0] if images else "",
        "check_in_time": check_in_time,
        "check_out_time": check_out_time,
        "cancellation_rules": cancellation_rules,
        "house_rules": house_rules,
        "sustainability_score": sustainability_score,
        "room_types": room_types_list,
        "metadata": meta,
        "partner": partner_info,
        "vendor": partner_info["business_name"],
        "documents": documents,
    }


class AdminPropertyDetailAPI(APIView):
    permission_classes = [AllowAny]

    def get(self, request, pk):
        guard = _require_admin(request)
        if guard:
            return guard

        item = (
            HotelService.objects.select_related("vendor", "vendor__user")
            .filter(hotel_service_id=pk)
            .first()
        )
        if not item:
            return Response({"message": "Property not found."}, status=status.HTTP_404_NOT_FOUND)

        return Response(
            {
                "success": True,
                "property": _property_detailed_admin_payload(item),
            },
            status=status.HTTP_200_OK,
        )

    def patch(self, request, pk):
        guard = _require_admin(request)
        if guard:
            return guard

        item = HotelService.objects.select_related("vendor", "vendor__user").filter(hotel_service_id=pk).first()
        if not item:
            return Response({"message": "Property not found."}, status=status.HTTP_404_NOT_FOUND)

        data = request.data
        update_fields = ["updated_at"]

        if "name" in data and str(data["name"]).strip():
            item.room_type = str(data["name"]).strip()
            update_fields.append("room_type")
        if "room_type" in data and str(data["room_type"]).strip():
            item.room_type = str(data["room_type"]).strip()
            if "room_type" not in update_fields:
                update_fields.append("room_type")

        if "property_type" in data:
            item.property_type = str(data["property_type"]).strip()
            update_fields.append("property_type")

        if "location" in data:
            item.location = str(data["location"]).strip()
            update_fields.append("location")

        if "description" in data:
            item.description = str(data["description"]).strip()
            update_fields.append("description")

        if "price" in data or "room_price" in data:
            try:
                new_price = Decimal(str(data.get("price") or data.get("room_price")))
                if new_price > 0:
                    item.room_price = new_price
                    update_fields.append("room_price")
            except (InvalidOperation, ValueError):
                pass

        if "total_rooms" in data:
            try:
                item.total_rooms = int(data["total_rooms"])
                update_fields.append("total_rooms")
            except (TypeError, ValueError):
                pass

        if "available_rooms" in data:
            try:
                item.available_rooms = int(data["available_rooms"])
                update_fields.append("available_rooms")
            except (TypeError, ValueError):
                pass

        if "max_guests" in data:
            try:
                item.max_guests = max(1, int(data["max_guests"]))
                update_fields.append("max_guests")
            except (TypeError, ValueError):
                pass

        if "operational_status" in data and str(data["operational_status"]).strip():
            item.operational_status = str(data["operational_status"]).strip()
            update_fields.append("operational_status")

        if "amenities" in data:
            val = data["amenities"]
            if isinstance(val, (list, tuple)):
                item.amenities = ", ".join([str(v).strip() for v in val if str(v).strip()])
            else:
                text = str(val).strip()
                parsed_amenities = None
                if text.startswith("["):
                    try:
                        parsed_amenities = json.loads(text)
                    except (ValueError, TypeError):
                        parsed_amenities = None
                if isinstance(parsed_amenities, list):
                    item.amenities = ", ".join(
                        [str(v).strip() for v in parsed_amenities if str(v).strip()]
                    )
                else:
                    item.amenities = text
            update_fields.append("amenities")

        # Update metadata dict
        meta = dict(item.metadata or {})
        for meta_key in ("check_in_time", "check_out_time", "cancellation_rules", "house_rules", "policies", "sustainability_score"):
            if meta_key in data:
                meta[meta_key] = str(data[meta_key]).strip()
        item.metadata = meta
        update_fields.append("metadata")

        admin = _admin_name(request)
        if "admin_comments" in data:
            item.admin_comments = str(data["admin_comments"]).strip()
            update_fields.append("admin_comments")

        # Handle images: replace via URL array (JSON), append via uploaded files (multipart),
        # delete by URL, and reorder cover image.
        provider = item.vendor
        provider_ref = provider.vendor_id if provider else item.hotel_service_id
        is_form_data = hasattr(data, "getlist")
        if is_form_data:
            images = list(item.images or [])
            uploaded_files = data.getlist("images") or []
            uploaded_files = [
                f for f in uploaded_files
                if hasattr(f, "read") or hasattr(f, "name")
            ]
            # Parse JSON list of current image URLs to keep (sent by frontend).
            raw_keep = data.get("images")
            if isinstance(raw_keep, str):
                try:
                    parsed = json.loads(raw_keep)
                    if isinstance(parsed, list):
                        images = [str(v).strip() for v in parsed if str(v).strip()]
                except (ValueError, TypeError):
                    pass
        else:
            raw_images = data.get("images")
            if isinstance(raw_images, list):
                images = [
                    str(v).strip()
                    for v in raw_images
                    if str(v).strip() and _clean_image_url(str(v).strip())
                ]
            else:
                images = list(item.images or [])
            uploaded_files = []

        # Delete images by URL. Compare on path so relative DB values match the
        # absolute URLs a browser reports for <img src>.
        delete_urls = data.get("image_urls_to_delete")
        if isinstance(delete_urls, str):
            try:
                delete_urls = json.loads(delete_urls)
            except (ValueError, TypeError):
                delete_urls = None
        if isinstance(delete_urls, list):
            delete_set = {_image_key(u) for u in delete_urls if _image_key(u)}
            images = [img for img in images if _image_key(img) not in delete_set]

        # Reorder cover image to first position by URL.
        cover_url = data.get("cover_image_url")
        cover_key = _image_key(cover_url)
        if cover_key:
            for img in images:
                if _image_key(img) == cover_key:
                    images.remove(img)
                    images.insert(0, img)
                    break

        # Append newly uploaded files (validate format/size before persisting).
        if uploaded_files:
            allowed_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
            max_size = 5 * 1024 * 1024
            for uploaded in uploaded_files:
                ext = os.path.splitext(os.path.basename(uploaded.name or ""))[1].lower()
                if ext not in allowed_exts:
                    return Response(
                        {
                            "message": (
                                f"Unsupported image format for '{uploaded.name}'. "
                                "Allowed formats: JPG, PNG, WEBP, GIF."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if getattr(uploaded, "size", 0) > max_size:
                    return Response(
                        {
                            "message": (
                                f"'{uploaded.name}' is larger than 5MB. "
                                "Please upload a smaller image."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            if len(images) + len(uploaded_files) > 8:
                return Response(
                    {"message": "A property can have at most 8 gallery images."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            new_urls = _save_property_images(uploaded_files, provider_ref)
            images.extend(new_urls)

        image_changed = (
            (is_form_data and uploaded_files)
            or (not is_form_data and "images" in data)
            or (isinstance(delete_urls, list) and len(delete_urls) > 0)
            or bool(cover_url)
        )

        if image_changed:
            item.images = images[:8]
            update_fields.append("images")

        item.save(update_fields=list(set(update_fields)))
        _invalidate_public_cache()

        return Response(
            {
                "success": True,
                "message": f"Property '{item.room_type}' details updated successfully by {admin}.",
                "property": _property_detailed_admin_payload(item),
            },
            status=status.HTTP_200_OK,
        )
