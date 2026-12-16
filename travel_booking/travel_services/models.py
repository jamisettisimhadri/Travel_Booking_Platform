import uuid
from decimal import Decimal

from django.db import models
from django.utils import timezone


def generate_booking_reference():
    """Human-readable, collision-resistant booking reference."""
    return "TW-" + timezone.now().strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:8].upper()


class ServiceProvider(models.Model):
    vendor_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        "travel_user.User",
        on_delete=models.CASCADE,
        related_name="service_providers"
    )

    business_name = models.CharField(max_length=150)

    address = models.CharField(
        max_length=255
    )

    type_of_business = models.CharField(
        max_length=100
    )

    contact_number = models.CharField(
        max_length=20
    )

    alternative_contact = models.CharField(
        max_length=20,
        blank=True
    )

    verification_status = models.BooleanField(
        default=False
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        db_table = "service_providers"
        indexes = [models.Index(fields=["type_of_business"], name="provider_type_idx")]  # matches 0005

    def __str__(self):
        return self.business_name


class HotelService(models.Model):
    """A vendor-owned property / experience listing.

    ``HotelService`` is the existing listing table used by the public search
    (it already links each row to ``ServiceProvider.vendor_id``), so the
    property workflow reuses it instead of introducing a duplicate listing
    table. Each property carries its *own* approval + publication state;
    approving a vendor never auto-publishes their properties.
    """

    CATEGORY_CHOICES = (
        ("stay", "Stays & Lodges"),
        ("flight", "Flights"),
        ("trek", "Hiking Adventures & Tours"),
        ("adventure", "Adventure Tours"),
        ("car_rental", "Car Rentals"),
        ("bike_rental", "Bike Rentals"),
        ("multi_city", "Multi-City Circuits"),
    )

    APPROVAL_CHOICES = (
        ("PENDING", "Pending Approval"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Rejected"),
        ("SUSPENDED", "Suspended"),
    )

    PUBLICATION_CHOICES = (
        ("DRAFT", "Draft / Unpublished"),
        ("PUBLISHED", "Published"),
    )

    hotel_service_id = models.AutoField(
        primary_key=True
    )

    vendor = models.ForeignKey(
        ServiceProvider,
        on_delete=models.CASCADE,
        related_name="hotel_services"
    )

    # Property/service name (kept as room_type for backwards compatibility
    # with the existing search, booking and seeded listing data).
    room_type = models.CharField(
        max_length=100
    )

    category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default="stay",
    )

    property_type = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    location = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    review = models.CharField(
        max_length=255,
        blank=True
    )

    description = models.TextField(
        blank=True,
        default="",
    )

    amenities = models.TextField(
        blank=True,
        default="",
    )

    # Media URLs (relative /media/... paths or absolute https URLs).
    images = models.JSONField(
        default=list,
        blank=True,
    )

    # Free-form, category-specific details (e.g. trek difficulty, duration,
    # route, guide, emergency contact). Stored as JSON so no parallel listing
    # tables are needed for each travel category.
    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    rating = models.CharField(
        max_length=20,
        blank=True
    )

    total_rooms = models.IntegerField()

    available_rooms = models.IntegerField()

    max_guests = models.PositiveIntegerField(
        default=2,
    )

    room_price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    # Operational state managed by the vendor.
    operational_status = models.CharField(
        max_length=30,
        blank=True,
        default="Active",
    )

    # Per-property moderation state managed by the admin portal.
    approval_status = models.CharField(
        max_length=20,
        choices=APPROVAL_CHOICES,
        default="PENDING",
    )

    publication_status = models.CharField(
        max_length=20,
        choices=PUBLICATION_CHOICES,
        default="DRAFT",
    )

    is_active = models.BooleanField(
        default=True,
    )

    admin_comments = models.TextField(
        blank=True,
        default="",
    )

    approved_by = models.CharField(
        max_length=150,
        blank=True,
        default="",
    )

    approved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "hotel_services"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["vendor_id", "room_price"], name="hotel_vendor_price_idx")]

    def __str__(self):
        return self.room_type


class FlightService(models.Model):
    flight_service_id = models.AutoField(
        primary_key=True
    )

    vendor = models.ForeignKey(
        ServiceProvider,
        on_delete=models.CASCADE,
        related_name="flight_services"
    )

    airline_name = models.CharField(
        max_length=150
    )

    flight_number = models.CharField(
        max_length=50
    )

    departure_airport = models.CharField(
        max_length=150
    )

    arrival_airport = models.CharField(
        max_length=150
    )

    departure_datetime = models.DateTimeField()

    arrival_datetime = models.DateTimeField()

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    total_seats = models.IntegerField()

    # Category filter attributes used by the dynamic search sidebar.
    stops = models.PositiveSmallIntegerField(default=0)
    baggage_allowance = models.CharField(max_length=40, blank=True, default="20 kg")
    travel_classes = models.CharField(max_length=150, blank=True, default="Economy")
    rating = models.CharField(max_length=20, blank=True, default="")

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "flight_services"
        indexes = [models.Index(fields=["departure_datetime"], name="flight_departure_idx")]  # matches 0005

    def __str__(self):
        return self.flight_number


class FlightSeat(models.Model):
    """A real, individually lockable seat for one scheduled flight."""
    STATUS_CHOICES = (("available", "Available"), ("held", "Held"), ("booked", "Booked"), ("unavailable", "Unavailable"))
    CABIN_CHOICES = (("economy", "Economy"), ("premium_economy", "Premium Economy"), ("business", "Business"))
    TYPE_CHOICES = (("window", "Window"), ("middle", "Middle"), ("aisle", "Aisle"))
    id = models.AutoField(primary_key=True)
    flight = models.ForeignKey(FlightService, on_delete=models.CASCADE, related_name="seat_inventory")
    seat_number = models.CharField(max_length=8)
    cabin_class = models.CharField(max_length=20, choices=CABIN_CHOICES, default="economy")
    seat_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    surcharge = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="available")
    hold_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "flight_seats"
        constraints = [models.UniqueConstraint(fields=["flight", "seat_number"], name="unique_flight_seat")]
        indexes = [models.Index(fields=["flight", "status"], name="flight_seat_status_idx")]


class BusService(models.Model):
    bus_service_id = models.AutoField(
        primary_key=True
    )

    vendor = models.ForeignKey(
        ServiceProvider,
        on_delete=models.CASCADE,
        related_name="bus_services"
    )

    bus_name = models.CharField(
        max_length=150
    )

    bus_number = models.CharField(
        max_length=50
    )

    departure_location = models.CharField(
        max_length=150
    )

    arrival_location = models.CharField(
        max_length=150
    )

    departure_datetime = models.DateTimeField()

    arrival_datetime = models.DateTimeField()

    bus_review = models.CharField(
        max_length=255,
        blank=True
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    total_seats = models.IntegerField()
    bus_type = models.CharField(max_length=20, default="semi_sleeper")
    is_ac = models.BooleanField(default=True)
    boarding_points = models.JSONField(default=list, blank=True)
    dropping_points = models.JSONField(default=list, blank=True)

    # Category filter attributes used by the dynamic search sidebar.
    bus_category = models.CharField(max_length=20, blank=True, default="Standard")
    is_volvo = models.BooleanField(default=False)
    rating = models.CharField(max_length=20, blank=True, default="")

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "bus_services"
        indexes = [models.Index(fields=["departure_datetime"], name="bus_departure_idx")]  # matches 0005

    def __str__(self):
        return self.bus_number


class BusSeat(models.Model):
    """A real, individually lockable berth or seat for one bus trip."""
    STATUS_CHOICES = (("available", "Available"), ("held", "Held"), ("booked", "Booked"), ("unavailable", "Unavailable"))
    DECK_CHOICES = (("lower", "Lower Deck"), ("upper", "Upper Deck"))
    KIND_CHOICES = (("seater", "Seater"), ("semi_sleeper", "Semi-Sleeper"), ("single_sleeper", "Single Sleeper"), ("double_sleeper", "Double Sleeper"))
    id = models.AutoField(primary_key=True)
    bus = models.ForeignKey(BusService, on_delete=models.CASCADE, related_name="seat_inventory")
    seat_number = models.CharField(max_length=12)
    deck = models.CharField(max_length=10, choices=DECK_CHOICES, default="lower")
    seat_kind = models.CharField(max_length=20, choices=KIND_CHOICES, default="seater")
    ladies_reserved = models.BooleanField(default=False)
    surcharge = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="available")
    hold_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bus_seats"
        constraints = [models.UniqueConstraint(fields=["bus", "seat_number"], name="unique_bus_seat")]
        indexes = [models.Index(fields=["bus", "status"], name="bus_seat_status_idx")]


class TrainService(models.Model):
    train_service_id = models.AutoField(
        primary_key=True
    )

    vendor = models.ForeignKey(
        ServiceProvider,
        on_delete=models.CASCADE,
        related_name="train_services"
    )

    train_name = models.CharField(
        max_length=150
    )

    train_number = models.CharField(
        max_length=50
    )

    departure_station = models.CharField(
        max_length=150
    )

    arrival_station = models.CharField(
        max_length=150
    )

    departure_datetime = models.DateTimeField()

    arrival_datetime = models.DateTimeField()

    total_seats = models.IntegerField()

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "train_services"
        indexes = [models.Index(fields=["departure_datetime"], name="train_departure_idx")]  # matches 0005

    def __str__(self):
        return self.train_number

class Booking(models.Model):
    """A confirmed stay or trek request made from the home page."""

    ITEM_TYPE_CHOICES = (
        ("stay", "Stay"),
        ("trek", "Trek"),
        ("adventure", "Adventure Tour"),
        ("flight", "Flight"),
        ("car_rental", "Car Rental"),
        ("bike_rental", "Bike Rental"),
        ("multi_city", "Multi-City Trip"),
        ("train", "Train"),
        ("bus", "Bus"),
    )

    SERVICE_TYPE_CHOICES = (
        ("stay", "Lodge & Stay"),
        ("trek", "Guided Trek & Expedition"),
        ("adventure", "Adventure Tour"),
        ("flight", "Flight"),
        ("car_rental", "Car Rental"),
        ("bike_rental", "Bike Rental"),
        ("multi_city", "Multi-City Trip"),
        ("train", "Train"),
        ("bus", "Bus"),
    )

    PAYMENT_STATUS_CHOICES = (
        ("PENDING", "Pending"),
        ("PAID", "Paid"),
        ("FAILED", "Failed"),
        ("REFUNDED", "Refunded"),
        ("PARTIALLY_REFUNDED", "Partially Refunded"),
    )

    STATUS_CHOICES = (
        ("pending", "Pending"),
        ("confirmed", "Confirmed"),
        ("cancelled", "Cancelled"),
        ("rescheduled", "Rescheduled"),
        ("completed", "Completed"),
    )

    REFUND_STATUS_CHOICES = (
        ("none", "Not requested"),
        ("pending", "Pending"),
        ("processed", "Processed"),
        ("failed", "Failed"),
        ("not_required", "Not required"),
    )

    booking_id = models.AutoField(primary_key=True)

    booking_reference = models.CharField(
        max_length=40,
        unique=True,
        default=generate_booking_reference,
        editable=False,
    )

    user = models.ForeignKey(
        "travel_user.User",
        on_delete=models.CASCADE,
        related_name="bookings",
    )

    item_type = models.CharField(
        max_length=20,
        choices=ITEM_TYPE_CHOICES,
        default="stay",
    )
    service_type = models.CharField(
        max_length=20,
        choices=SERVICE_TYPE_CHOICES,
        blank=True,
        default="",
    )
    item_name = models.CharField(max_length=150)
    location = models.CharField(max_length=150, blank=True)
    destination = models.CharField(max_length=200, blank=True, default="")

    check_in = models.DateField()
    check_out = models.DateField(null=True, blank=True)
    travel_date = models.DateField(null=True, blank=True)
    return_date = models.DateField(null=True, blank=True)
    guests = models.PositiveIntegerField(default=1)

    price_per_night = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )
    subtotal = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    taxes = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    fees = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)

    guest_name = models.CharField(max_length=150, blank=True, default="")
    guest_email = models.EmailField(blank=True, default="")
    guest_phone = models.CharField(max_length=30, blank=True, default="")
    passenger_details = models.TextField(blank=True, default="")
    selected_seat_numbers = models.JSONField(default=list, blank=True)
    seat_charge = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    boarding_point = models.CharField(max_length=150, blank=True, default="")
    dropping_point = models.CharField(max_length=150, blank=True, default="")

    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS_CHOICES,
        default="PENDING",
    )
    payment_reference = models.CharField(max_length=120, blank=True, default="")
    payment_method = models.CharField(max_length=50, blank=True, default="")
    payment_currency = models.CharField(max_length=10, blank=True, default="")
    razorpay_order_id = models.CharField(max_length=255, blank=True, default="")
    razorpay_payment_id = models.CharField(max_length=255, blank=True, default="")
    paid_at = models.DateTimeField(null=True, blank=True)

    # Refund audit trail. ``refund_status`` only becomes ``processed`` once
    # Razorpay confirms the refund; a failed request keeps the booking
    # cancelled but leaves the refund flagged for support follow-up.
    refund_id = models.CharField(max_length=255, blank=True, default="")
    refund_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    refund_status = models.CharField(
        max_length=20, choices=REFUND_STATUS_CHOICES, default="none"
    )
    refund_requested_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)

    partner = models.ForeignKey(
        ServiceProvider,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bookings",
    )
    partner_name = models.CharField(max_length=200, blank=True, default="")
    partner_email = models.EmailField(blank=True, default="")

    cancellation_policy = models.TextField(
        blank=True,
        default=(
            "Free cancellation up to 48 hours before the experience starts. "
            "Cancellations inside 48 hours may be non-refundable. Please contact "
            "Tripway support to cancel or reschedule."
        ),
    )

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="confirmed")
    verification_token = models.UUIDField(
        default=uuid.uuid4, unique=True, editable=False
    )

    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    confirmation_email_sent = models.BooleanField(default=False)
    pending_email_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bookings"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user_id", "-created_at"], name="bookings_user_created_idx"),
            models.Index(fields=["status", "payment_status", "created_at"], name="bookings_status_pay_idx"),
            models.Index(fields=["payment_status", "travel_date"], name="bookings_pay_travel_idx"),
            models.Index(fields=["partner_id", "-created_at"], name="bookings_partner_created_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.service_type:
            self.service_type = self.item_type or "stay"
        if not self.destination:
            self.destination = self.location
        if self.subtotal is None:
            self.subtotal = self.total_amount
        super().save(*args, **kwargs)

    @property
    def service_label(self):
        return dict(self.SERVICE_TYPE_CHOICES).get(
            self.service_type or self.item_type, "Travel Service"
        )

    @property
    def is_date_range(self):
        return (self.service_type or self.item_type) in ("stay", "car_rental", "bike_rental", "multi_city")

    @property
    def balance_due(self):
        if self.payment_status == "PAID":
            return Decimal("0.00")
        return self.total_amount or Decimal("0.00")

    def __str__(self):
        return f"{self.item_name} — {self.user_id}"


class BookingSeat(models.Model):
    """Links a booking to its selected inventory row until payment settles."""
    id = models.AutoField(primary_key=True)
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="seat_reservations")
    flight_seat = models.ForeignKey(FlightSeat, null=True, blank=True, on_delete=models.PROTECT, related_name="reservations")
    bus_seat = models.ForeignKey(BusSeat, null=True, blank=True, on_delete=models.PROTECT, related_name="reservations")
    seat_number = models.CharField(max_length=12)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "booking_seats"
        constraints = [
            models.UniqueConstraint(fields=["booking", "seat_number"], name="unique_booking_seat"),
        ]
