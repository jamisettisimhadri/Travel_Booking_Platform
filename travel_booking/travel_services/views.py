"""Public listing/search and vendor/admin property APIs.

The public Home Page, global search, Vendor Dashboard and Admin Portal all use
the same ``HotelService`` rows (the existing property table linked to
``ServiceProvider.vendor_id``). A listing is publicly visible only when its own
``approval_status`` is APPROVED, it is PUBLISHED, active, and its provider is
verified/active. Approving a vendor never auto-approves their properties.
"""

import os
import re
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
    "multi city": "multi_city",
    "multi-city": "multi_city",
    "multi_city": "multi_city",
    "train": "train",
    "trains": "train",
    "bus": "bus",
    "buses": "bus",
}

LEGACY_CATEGORIES = ("flight", "train", "bus")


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
    return {
        "id": item.hotel_service_id,
        "property_id": item.hotel_service_id,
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
        "metadata": item.metadata or {},
        "max_guests": item.max_guests or 1,
        "total_rooms": item.total_rooms,
        "available_rooms": item.available_rooms,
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
    amenities = _split_values(params.get("amenities"))
    property_types = _split_values(
        params.get("property_type") or params.get("vehicle_type") or params.get("adventure_type")
    )
    rooms = (params.get("rooms") or "").strip()
    dropoff_location = (params.get("dropoff_location") or params.get("drop_off_location") or "").strip()
    min_price = (params.get("min_price") or params.get("price_min") or "").strip()
    max_price = (params.get("max_price") or params.get("price_max") or "").strip()
    guests = (params.get("guests") or params.get("max_guests") or "").strip()
    min_rating = (params.get("min_rating") or params.get("rating_min") or "").strip()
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


def _apply_transport_filters(queryset, params, departure_field, arrival_field):
    """Apply Home/results search fields to legacy transport inventory."""
    from_term = (params.get("from") or "").strip()
    to_term = (params.get("to") or "").strip()
    if from_term:
        queryset = queryset.filter(**{f"{departure_field}__icontains": from_term})
    if to_term:
        queryset = queryset.filter(**{f"{arrival_field}__icontains": to_term})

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
            import json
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
    """Lightweight destination/property autocomplete for the Home Page.

    Only the same public listings served by ``PublicPropertyListAPI`` can
    appear here. Destination labels are derived from listing locations, and
    property matches cover name, property type and location (never vendor
    identity).
    """

    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request):
        params = request.query_params
        query = (params.get("q") or "").strip()[:80]
        empty = {"query": query, "destinations": [], "properties": []}
        if len(query) < 2:
            return Response(empty, status=status.HTTP_200_OK)

        category = _normalize_category(params.get("category") or params.get("service_type"))
        if category in LEGACY_CATEGORIES:
            return Response(empty, status=status.HTTP_200_OK)

        base = _public_properties_queryset()
        if category == "adventure":
            base = base.filter(category__in=("adventure", "trek"))
        elif category:
            base = base.filter(category=category)

        matches = list(
            base.filter(
                Q(room_type__icontains=query)
                | Q(property_type__icontains=query)
                | Q(location__icontains=query)
            )[:20]
        )

        destinations = {}
        for item in matches:
            location = item.location or _provider_location(item.vendor)
            value, label = _suggestion_location(location, query)
            key = value.casefold()
            if not key or key in destinations:
                continue
            destinations[key] = {
                "label": label,
                "value": value,
                "count": base.filter(location__icontains=value).count(),
            }

        def rank(item):
            needle = query.casefold()
            if needle in (item.room_type or "").casefold():
                return 0
            if needle in (item.property_type or "").casefold():
                return 1
            return 2

        properties = []
        for item in sorted(matches, key=rank)[:6]:
            item_category = _normalize_category(item.category) or "stay"
            properties.append({
                "id": item.hotel_service_id,
                "name": item.room_type,
                "location": item.location or _provider_location(item.vendor),
                "category": item_category,
                "category_label": CATEGORY_LABELS.get(item_category, "Travel Service"),
                "property_type": item.property_type or "",
                "price": str(item.room_price),
                "rating": item.rating or "",
            })

        return Response(
            {
                "query": query,
                "destinations": list(destinations.values())[:6],
                "properties": properties,
            },
            status=status.HTTP_200_OK,
        )


def _property_facets(params):
    """Filter options for the results sidebar.

    Facets are computed without the property-type and amenity filters so the
    sidebar keeps offering alternatives while the customer narrows the list.
    """
    facet_params = params.copy()
    for key in ("property_type", "vehicle_type", "adventure_type", "amenities"):
        try:
            facet_params.pop(key, None)
        except (AttributeError, KeyError):
            pass

    facet_items = list(_filter_properties(_public_properties_queryset(), facet_params)[:500])
    type_counts = {}
    amenity_counts = {}
    prices = []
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

    return {
        "property_types": [
            {"value": value, "count": count}
            for value, count in sorted(type_counts.items(), key=lambda row: (-row[1], row[0].lower()))
        ],
        "amenities": [
            {"value": value, "count": count}
            for value, count in sorted(amenity_counts.items(), key=lambda row: (-row[1], row[0].lower()))
        ],
        "price_min": min(prices) if prices else 0,
        "price_max": max(prices) if prices else 0,
    }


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
                "leg_destination", "leg_date",
            )
        )
        if not term and not has_filters:
            return Response({"results": [], "count": 0})

        cache_params = {key: params.get(key) for key in params.keys()}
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
                ).select_related("vendor", "vendor__user")[:20]
                for flight in flights:
                    results.append({
                        "id": f"flight-{flight.flight_service_id}",
                        "property_id": None,
                        "type": "flight",
                        "category": "flight",
                        "service_label": "Flight",
                        "category_label": "Flights",
                        "name": f"{flight.airline_name} {flight.flight_number}",
                        "location": f"{flight.departure_airport} \u2192 {flight.arrival_airport}",
                        "destination": flight.arrival_airport,
                        "description": "",
                        "amenities": [],
                        "images": [],
                        "image": "",
                        "price": str(flight.price),
                        "rating": "",
                        "max_guests": flight.total_seats,
                        "departure_date": flight.departure_datetime.date().isoformat(),
                        "service_id": flight.flight_service_id,
                        "seat_selection": True,
                        "partner_id": flight.vendor_id,
                        "vendor_id": flight.vendor_id,
                        "vendor": flight.vendor.business_name if flight.vendor else "",
                    })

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
                ).select_related("vendor", "vendor__user")[:20]
                for train in trains:
                    results.append({
                        "id": f"train-{train.train_service_id}",
                        "property_id": None,
                        "type": "train",
                        "category": "train",
                        "service_label": "Train",
                        "category_label": "Train",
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
                        "service_id": train.train_service_id,
                        "seat_selection": False,
                        "partner_id": train.vendor_id,
                        "vendor_id": train.vendor_id,
                        "vendor": train.vendor.business_name if train.vendor else "",
                    })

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
                ).select_related("vendor", "vendor__user")[:20]
                for bus in buses:
                    results.append({
                        "id": f"bus-{bus.bus_service_id}",
                        "property_id": None,
                        "type": "bus",
                        "category": "bus",
                        "service_label": "Bus",
                        "category_label": "Bus",
                        "name": f"{bus.bus_name} {bus.bus_number}",
                        "location": f"{bus.departure_location} \u2192 {bus.arrival_location}",
                        "destination": bus.arrival_location,
                        "description": "",
                        "amenities": [],
                        "images": [],
                        "image": "",
                        "price": str(bus.price),
                        "rating": "",
                        "max_guests": bus.total_seats,
                        "departure_date": bus.departure_datetime.date().isoformat(),
                        "service_id": bus.bus_service_id,
                        "seat_selection": True,
                        "partner_id": bus.vendor_id,
                        "vendor_id": bus.vendor_id,
                        "vendor": bus.vendor.business_name if bus.vendor else "",
                    })

        payload = {"results": results, "count": len(results)}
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
