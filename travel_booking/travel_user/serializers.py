import datetime
import re

from django.utils import timezone
from rest_framework import serializers

from .models import (
    LoginHistory,
    NotificationPreference,
    PaymentMethod,
    SavedTraveller,
    User,
    UserSession,
    WishlistItem,
)
from travel_services.models import Booking

PHONE_RE = re.compile(r"^\+?[0-9]{7,15}$")


class ProfileDateField(serializers.DateField):
    """``User.date_of_birth`` is a DateTimeField but the UI edits a date.

    Read as a plain ``YYYY-MM-DD`` string and store an aware midnight so the
    project's timezone support stays happy.
    """

    def to_internal_value(self, value):
        parsed = super().to_internal_value(value)
        if parsed is None:
            return None
        return timezone.make_aware(datetime.datetime.combine(parsed, datetime.time.min))

    def to_representation(self, value):
        if value is None:
            return None
        if isinstance(value, datetime.datetime):
            value = timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
        return value.strftime(self.format or '%Y-%m-%d')


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['user_id', 'first_name', 'last_name', 'email', 'phone_number', 'password','otp', 'otp_created_at', 'otp_verified','active','role']
        read_only_fields = ['user_id', 'otp_created_at', 'otp_verified', 'active','role']


class ProfileSerializer(serializers.ModelSerializer):
    """The fields a traveller may see and edit about themselves.

    ``email`` is read-only: it is the login identity, so changing it would
    require re-verification. ``role`` is set by staff.
    """

    date_of_birth = ProfileDateField(
        required=False, allow_null=True, format='%Y-%m-%d'
    )
    phone_number = serializers.CharField(
        required=False, allow_blank=True, max_length=20
    )
    luggage_weight = serializers.IntegerField(
        required=False, allow_null=True, min_value=0, max_value=100
    )
    profile_photo_url = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'user_id',
            'first_name',
            'last_name',
            'email',
            'phone_number',
            'date_of_birth',
            'address',
            'emergency_number',
            'trip_type',
            'pnr_number',
            'flight_seat_number',
            'luggage_weight',
            'role',
            'created_at',
            'profile_photo',
            'profile_photo_url',
            'gender',
            'country',
            'state',
            'city',
            'pin_code',
            'preferred_destinations',
            'accommodation_preferences',
            'transport_preferences',
            'budget_range',
            'food_preferences',
            'preferred_language',
            'favourite_activities',
            'emergency_contact_name',
            'emergency_relationship',
            'emergency_alt_number',
            'emergency_email',
            'two_factor_enabled',
        ]
        read_only_fields = ['user_id', 'email', 'role', 'created_at', 'profile_photo_url']

    def get_profile_photo_url(self, obj):
        photo = getattr(obj, "profile_photo", None)
        if photo and getattr(photo, "url", ""):
            return photo.url
        return ""

    def validate_profile_photo(self, value):
        if not value:
            return None
        # 5MB limit
        if hasattr(value, "size") and value.size > 5 * 1024 * 1024:
            raise serializers.ValidationError("Profile photo must be 5MB or smaller.")
        name = (getattr(value, "name", "") or "").lower()
        ext = name.rsplit(".", 1)[-1] if "." in name else ""
        content_type = (getattr(value, "content_type", "") or "").lower()
        allowed_ext = {"jpg", "jpeg", "png"}
        allowed_types = {"image/jpeg", "image/png"}
        if ext not in allowed_ext or (content_type and content_type not in allowed_types):
            raise serializers.ValidationError("Profile photo must be JPG, JPEG or PNG.")
        return value

    def validate_phone_number(self, value):
        value = (value or '').strip()
        if value and not PHONE_RE.match(value):
            raise serializers.ValidationError(
                "Enter a valid phone number (7-15 digits, optional leading +)."
            )
        return value

    def validate_emergency_number(self, value):
        value = (value or '').strip()
        if value and not PHONE_RE.match(value):
            raise serializers.ValidationError(
                "Enter a valid emergency contact number (7-15 digits, optional leading +)."
            )
        return value

    def validate_emergency_alt_number(self, value):
        value = (value or '').strip()
        if value and not PHONE_RE.match(value):
            raise serializers.ValidationError(
                "Enter a valid alternative phone number (7-15 digits, optional leading +)."
            )
        return value

    def validate_date_of_birth(self, value):
        if value is None:
            return value

        if value.date() >= timezone.localdate():
            raise serializers.ValidationError("Date of birth must be in the past.")
        return value


class SavedTravellerSerializer(serializers.ModelSerializer):
    class Meta:
        model = SavedTraveller
        fields = [
            'id',
            'full_name',
            'date_of_birth',
            'gender',
            'nationality',
            'relationship',
            'passport_number',
            'passport_expiry',
            'special_assistance',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def validate_date_of_birth(self, value):
        if value and value >= timezone.localdate():
            raise serializers.ValidationError("Date of birth must be in the past.")
        return value


class WishlistSerializer(serializers.ModelSerializer):
    class Meta:
        model = WishlistItem
        fields = [
            'id',
            'service_type',
            'item_name',
            'location',
            'price',
            'image_url',
            'description',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']


class PaymentMethodSerializer(serializers.ModelSerializer):
    """Never exposes a raw card number/CVV — only brand/last4/expiry/token."""

    class Meta:
        model = PaymentMethod
        fields = [
            'id',
            'brand',
            'last4',
            'expiry_month',
            'expiry_year',
            'holder_name',
            'provider',
            'token_status',
            'is_default',
            'created_at',
        ]
        read_only_fields = [
            'id', 'provider', 'token_status', 'created_at', 'last4',
        ]


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationPreference
        fields = [
            'booking_emails',
            'payment_notifications',
            'travel_reminders',
            'cancellation_updates',
            'promotional_emails',
            'sms_notifications',
            'whatsapp_notifications',
            'updated_at',
        ]
        read_only_fields = ['updated_at']


class LoginHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = LoginHistory
        fields = ['id', 'login_at', 'ip_address', 'user_agent', 'method', 'success']
        read_only_fields = fields


class UserSessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserSession
        fields = [
            'id',
            'user_agent',
            'ip_address',
            'created_at',
            'last_seen',
            'is_revoked',
        ]
        read_only_fields = fields


class BookingSerializer(serializers.ModelSerializer):
    """Read/write representation of a travel booking.

    ``total_amount``, taxes, fees and status are always computed by the
    server. Travellers can supply their contact and passenger details.
    """

    ticket_download_url = serializers.SerializerMethodField()
    ticket_url = serializers.SerializerMethodField()
    verification_url = serializers.SerializerMethodField()
    invoice_download_url = serializers.SerializerMethodField()
    invoice_url = serializers.SerializerMethodField()
    is_cancellable = serializers.SerializerMethodField()
    cancellation_reason = serializers.SerializerMethodField()
    cancellation_refund_amount = serializers.SerializerMethodField()
    cancellation_refund_percentage = serializers.SerializerMethodField()
    cancellation_deadline = serializers.SerializerMethodField()
    refund_status = serializers.SerializerMethodField()
    refund_amount = serializers.SerializerMethodField()
    refund_requested_at = serializers.SerializerMethodField()
    refunded_at = serializers.SerializerMethodField()

    class Meta:
        model = Booking
        fields = [
            'booking_id',
            'booking_reference',
            'item_type',
            'service_type',
            'item_name',
            'location',
            'destination',
            'check_in',
            'check_out',
            'travel_date',
            'return_date',
            'guests',
            'price_per_night',
            'subtotal',
            'taxes',
            'fees',
            'total_amount',
            'guest_name',
            'guest_email',
            'guest_phone',
            'passenger_details',
            'selected_seat_numbers',
            'seat_charge',
            'boarding_point',
            'dropping_point',
            'payment_status',
            'payment_reference',
            'payment_method',
            'payment_currency',
            'razorpay_order_id',
            'razorpay_payment_id',
            'paid_at',
            'partner_name',
            'partner_email',
            'cancellation_policy',
            'status',
            'confirmation_email_sent',
            'pending_email_sent',
            'ticket_download_url',
            'ticket_url',
            'verification_url',
            'invoice_download_url',
            'invoice_url',
            'is_cancellable',
            'cancellation_reason',
            'cancellation_refund_amount',
            'cancellation_refund_percentage',
            'cancellation_deadline',
            'refund_status',
            'refund_amount',
            'refund_requested_at',
            'refunded_at',
            'created_at',
        ]
        read_only_fields = [
            'booking_id',
            'booking_reference',
            'subtotal',
            'taxes',
            'fees',
            'total_amount',
            'payment_status',
            'payment_reference',
            'payment_method',
            'payment_currency',
            'razorpay_order_id',
            'razorpay_payment_id',
            'paid_at',
            'partner_name',
            'partner_email',
            'cancellation_policy',
            'selected_seat_numbers',
            'seat_charge',
            'boarding_point',
            'dropping_point',
            'status',
            'confirmation_email_sent',
            'pending_email_sent',
            'ticket_download_url',
            'ticket_url',
            'verification_url',
            'invoice_download_url',
            'invoice_url',
            'is_cancellable',
            'cancellation_reason',
            'cancellation_refund_amount',
            'cancellation_refund_percentage',
            'cancellation_deadline',
            'refund_status',
            'refund_amount',
            'refund_requested_at',
            'refunded_at',
            'created_at',
        ]

    def _cancellation_quote(self, obj):
        cached = getattr(obj, "_cancellation_quote_cache", None)
        if cached is None:
            from travel_services.cancellation import cancellation_quote

            cached = cancellation_quote(obj)
            obj._cancellation_quote_cache = cached
        return cached

    def get_is_cancellable(self, obj):
        return bool(self._cancellation_quote(obj)["cancellable"])

    def get_cancellation_reason(self, obj):
        return self._cancellation_quote(obj)["reason"]

    def get_cancellation_refund_amount(self, obj):
        return str(self._cancellation_quote(obj)["refund_amount"])

    def get_cancellation_refund_percentage(self, obj):
        return int(self._cancellation_quote(obj)["refund_percentage"])

    def get_cancellation_deadline(self, obj):
        return self._cancellation_quote(obj)["free_cancellation_deadline"]

    def get_refund_status(self, obj):
        return obj.refund_status or "none"

    def get_refund_amount(self, obj):
        return str(obj.refund_amount) if obj.refund_amount is not None else "0.00"

    def get_refund_requested_at(self, obj):
        return obj.refund_requested_at.isoformat() if obj.refund_requested_at else None

    def get_refunded_at(self, obj):
        return obj.refunded_at.isoformat() if obj.refunded_at else None

    def get_ticket_download_url(self, obj):
        return f"/api/notifications/bookings/{obj.booking_id}/ticket/"

    def get_ticket_url(self, obj):
        return f"/booking/ticket/{obj.verification_token}/"

    def get_verification_url(self, obj):
        return f"/booking/verify/{obj.verification_token}/"

    def get_invoice_download_url(self, obj):
        return f"/api/notifications/bookings/{obj.booking_id}/invoice/"

    def get_invoice_url(self, obj):
        return f"/booking/invoice/{obj.verification_token}/"
