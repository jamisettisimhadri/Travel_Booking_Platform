from django.contrib.auth.hashers import make_password, check_password
from django.db import models


class User(models.Model):
    user_id = models.AutoField(primary_key=True)
    profile_id = models.IntegerField(null=True, blank=True)

    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)

    email = models.EmailField(unique=True)
    password = models.CharField(max_length=255)

    phone_number = models.CharField(max_length=20)

    date_of_birth = models.DateTimeField(
        null=True,
        blank=True
    )

    address = models.CharField(
        max_length=255,
        blank=True
    )

    luggage_weight = models.IntegerField(
        null=True,
        blank=True
    )

    emergency_number = models.CharField(
        max_length=20,
        blank=True
    )

    trip_type = models.CharField(
        max_length=50,
        blank=True
    )

    pnr_number = models.CharField(
        max_length=50,
        blank=True
    )

    role = models.CharField(
        max_length=50,
        default="user"
    )

    flight_seat_number = models.CharField(
        max_length=20,
        blank=True
    )
    profile_photo = models.ImageField(
        upload_to="profile_photos/", null=True, blank=True
    )
    gender = models.CharField(max_length=20, blank=True, default="")
    country = models.CharField(max_length=100, blank=True, default="India")
    state = models.CharField(max_length=100, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    pin_code = models.CharField(max_length=20, blank=True, default="")

    # Travel preferences
    preferred_destinations = models.TextField(blank=True, default="")
    accommodation_preferences = models.CharField(max_length=150, blank=True, default="")
    transport_preferences = models.CharField(max_length=150, blank=True, default="")
    budget_range = models.CharField(max_length=100, blank=True, default="")
    food_preferences = models.CharField(max_length=150, blank=True, default="")
    preferred_language = models.CharField(max_length=50, blank=True, default="")
    favourite_activities = models.TextField(blank=True, default="")

    # Emergency contact (expanded)
    emergency_contact_name = models.CharField(max_length=150, blank=True, default="")
    emergency_relationship = models.CharField(max_length=100, blank=True, default="")
    emergency_alt_number = models.CharField(max_length=20, blank=True, default="")
    emergency_email = models.EmailField(blank=True, default="")

    two_factor_enabled = models.BooleanField(default=False)
    otp = models.CharField(max_length=6, null=True, blank=True)
    otp_created_at = models.DateTimeField(null=True, blank=True)
    otp_verified = models.BooleanField(default=False)
    # Which delivery path produced the current code: "local" (we generate and
    # store it) or "twilio_verify" (Twilio generates and validates it).
    otp_channel = models.CharField(max_length=20, blank=True, default="")
    active = models.BooleanField(default=True)

    # Razorpay customer used for saved-card tokenisation. Created lazily (and
    # best-effort at registration) so checkout can pass ``customer_id`` and
    # Razorpay can authenticate the customer and list their saved cards.
    razorpay_customer_id = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        unique=True,
        help_text="Razorpay customer id used for saved-card tokenisation.",
    )
    saved_cards_synced_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "users"
        indexes = [
            models.Index(fields=["phone_number"], name="users_phone_idx"),
            models.Index(fields=["role"], name="users_role_idx"),
        ]

    def save(self, *args, **kwargs):
        """Optimize profile photo on save (resize to 512px max, JPEG quality 80)."""
        if self.profile_photo and not getattr(self, "_photo_processed", False):
            try:
                from PIL import Image
                from io import BytesIO
                from django.core.files.uploadedfile import InMemoryUploadedFile

                img_path = self.profile_photo.path if hasattr(self.profile_photo, "path") else None
                if img_path and __import__("os").path.exists(img_path):
                    with Image.open(img_path) as img:
                        img = img.convert("RGB")
                        img.thumbnail((512, 512))
                        buffer = BytesIO()
                        # Keep PNG transparency-ish via JPEG convert is fine for avatar.
                        img.save(buffer, format="JPEG", quality=80, optimize=True)
                        buffer.seek(0)
                        orig_name = __import__("os").path.basename(img_path)
                        self.profile_photo.save(
                            orig_name,
                            InMemoryUploadedFile(buffer, None, orig_name, "image/jpeg", buffer.tell(), None),
                            save=False,
                        )
                        # Remove old file if different name
                        self._photo_processed = True
            except Exception:
                # Never break user save on image errors.
                pass
        super().save(*args, **kwargs)

    def set_password(self, raw_password):
        self.password = make_password(raw_password)

    def check_password(self, raw_password):
        return check_password(raw_password, self.password)

    # DRF permission classes (IsAuthenticated) read these. Django's real auth
    # user has them for free; this model must expose the same contract.
    @property
    def is_authenticated(self):
        return True

    @property
    def is_anonymous(self):
        return False

    def get_full_name(self):
        return f"{self.first_name or ''} {self.last_name or ''}".strip()

    def get_short_name(self):
        return (self.first_name or "").strip() or (self.email or "").split("@")[0]

    def __str__(self):
        return self.email


class Vendor(models.Model):
    """Registered outfitter / vendor entity with lifecycle status."""
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name="vendors")
    owner_name = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=20)
    password_hash = models.CharField(max_length=255)

    # Business Information
    business_name = models.CharField(max_length=200)
    business_type = models.CharField(max_length=100)
    business_description = models.TextField(blank=True, default="")
    business_email = models.EmailField(blank=True, default="")
    business_phone = models.CharField(max_length=20, blank=True, default="")
    website = models.URLField(max_length=255, blank=True, default="")

    # Business Address
    country = models.CharField(max_length=100, default="India")
    state = models.CharField(max_length=100, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    business_address = models.TextField()
    pin_code = models.CharField(max_length=20, blank=True, default="")

    # Bank Details
    bank_holder_name = models.CharField(max_length=150, blank=True, default="")
    bank_name = models.CharField(max_length=150, blank=True, default="")
    account_number = models.CharField(max_length=50, blank=True, default="")
    ifsc_code = models.CharField(max_length=30, blank=True, default="")
    upi_id = models.CharField(max_length=100, blank=True, default="")

    # Application & Account Status
    application_status = models.CharField(max_length=50, default="PENDING")  # PENDING, UNDER_REVIEW, ACTION_REQUIRED, APPROVED, REJECTED, SUSPENDED
    account_status = models.CharField(max_length=50, default="INACTIVE")      # INACTIVE, ACTIVE, SUSPENDED
    vendor_verified = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "vendors"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.business_name} ({self.owner_name})"

    def set_password(self, raw_password):
        self.password_hash = make_password(raw_password)

    def check_password(self, raw_password):
        return check_password(raw_password, self.password_hash)


class VendorDocuments(models.Model):
    """Uploaded compliance documents for vendor applications."""
    id = models.AutoField(primary_key=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name="documents")
    document_type = models.CharField(max_length=100)  # PAN Card, GST Certificate, Business Registration Certificate, Identity Proof
    file_path = models.CharField(max_length=255, blank=True, default="")
    file_name = models.CharField(max_length=255, blank=True, default="")
    verification_status = models.CharField(max_length=50, default="PENDING")  # PENDING, VERIFIED, REJECTED
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "vendor_documents"
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"{self.document_type} — Vendor #{self.vendor_id}"


class VendorApplications(models.Model):
    """Application dossier tracking for admin review and lifecycle."""
    id = models.AutoField(primary_key=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name="applications")
    application_number = models.CharField(max_length=50, unique=True)  # e.g. APP-2026-9182
    application_status = models.CharField(max_length=50, default="PENDING")  # PENDING, UNDER_REVIEW, ACTION_REQUIRED, APPROVED, REJECTED
    admin_comments = models.TextField(blank=True, default="")
    rejection_reason = models.TextField(blank=True, default="")
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        db_table = "vendor_applications"
        ordering = ["-submitted_at"]

    def __str__(self):
        return f"{self.application_number} ({self.application_status})"


class SavedTraveller(models.Model):
    """Family member / travel companion saved by a traveller."""

    GENDER_CHOICES = (
        ("female", "Female"),
        ("male", "Male"),
        ("other", "Other"),
        ("prefer_not_to_say", "Prefer not to say"),
    )
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_travellers")
    full_name = models.CharField(max_length=150)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=20, blank=True, default="", choices=GENDER_CHOICES)
    nationality = models.CharField(max_length=100, blank=True, default="")
    relationship = models.CharField(max_length=100, blank=True, default="")
    passport_number = models.CharField(max_length=50, blank=True, default="")
    passport_expiry = models.DateField(null=True, blank=True)
    special_assistance = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "saved_travellers"
        ordering = ["full_name"]
        indexes = [
            models.Index(fields=["user_id", "full_name"], name="traveller_user_idx"),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.relationship or 'companion'})"


class WishlistItem(models.Model):
    """A place/service saved to the traveller's wishlist."""

    SERVICE_TYPES = (
        ("stay", "Stay / Lodge"),
        ("flight", "Flight"),
        ("trek", "Guided Trek"),
        ("adventure", "Adventure Tour"),
        ("car_rental", "Car Rental"),
        ("multi_city", "Multi-City Trip"),
        ("destination", "Destination"),
        ("train", "Train"),
        ("bus", "Bus"),
    )
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="wishlist")
    service_type = models.CharField(max_length=20, choices=SERVICE_TYPES, default="stay")
    item_name = models.CharField(max_length=200)
    location = models.CharField(max_length=200, blank=True, default="")
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    image_url = models.URLField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "wishlist_items"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "service_type", "item_name"],
                name="unique_wishlist_item",
            )
        ]
        indexes = [
            models.Index(
                fields=["user_id", "service_type", "-created_at"],
                name="wishlist_user_type_idx",
            ),
        ]

    def __str__(self):
        return f"{self.item_name} ({self.service_type})"


class PaymentMethod(models.Model):
    """Tokenised saved payment method. Never store raw card number or CVV."""

    BRANDS = (
        ("visa", "Visa"),
        ("mastercard", "Mastercard"),
        ("amex", "Amex"),
        ("rupay", "RuPay"),
        ("maestro", "Maestro"),
        ("diners", "Diners Club"),
        ("jcb", "JCB"),
        ("unionpay", "Union Pay"),
        ("other", "Other"),
    )
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="payment_methods")
    brand = models.CharField(max_length=20, default="other", choices=BRANDS)
    last4 = models.CharField(max_length=4, blank=True, default="")
    expiry_month = models.PositiveSmallIntegerField(null=True, blank=True)
    expiry_year = models.PositiveSmallIntegerField(null=True, blank=True)
    holder_name = models.CharField(max_length=150, blank=True, default="")
    # Genuine provider token (``token_...`` from Razorpay). Legacy local-only
    # rows may still hold a ``tok_...`` value; those are never sent to Razorpay.
    provider_token = models.CharField(max_length=120, unique=True)
    provider = models.CharField(max_length=20, blank=True, default="razorpay")
    # Razorpay card id returned with the payment, when available.
    card_id = models.CharField(max_length=64, blank=True, default="")
    token_status = models.CharField(max_length=20, blank=True, default="active")
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "payment_methods"
        ordering = ["-is_default", "-created_at"]
        indexes = [
            models.Index(fields=["user_id", "-is_default"], name="payment_user_idx"),
        ]

    def __str__(self):
        return f"{self.brand} •••• {self.last4}"


class NotificationPreference(models.Model):
    """Email/SMS/WhatsApp consent toggles for a traveller."""

    id = models.AutoField(primary_key=True)

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="notification_preference"
    )
    booking_emails = models.BooleanField(default=True)
    payment_notifications = models.BooleanField(default=True)
    travel_reminders = models.BooleanField(default=True)
    cancellation_updates = models.BooleanField(default=True)
    promotional_emails = models.BooleanField(default=False)
    sms_notifications = models.BooleanField(default=False)
    whatsapp_notifications = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "notification_preferences"

    def __str__(self):
        return f"Notifications for {self.user.email}"


class LoginHistory(models.Model):
    """Audit of sign-in attempts for the Security section."""

    METHOD_CHOICES = (
        ("password", "Password"),
        ("google", "Google"),
        ("otp", "OTP"),
    )
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="login_history")
    login_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True, default="")
    method = models.CharField(max_length=20, default="password", choices=METHOD_CHOICES)
    success = models.BooleanField(default=True)

    class Meta:
        db_table = "login_history"
        ordering = ["-login_at"]
        indexes = [
            models.Index(
                fields=["user_id", "-login_at"], name="login_history_idx"
            ),
        ]

    def __str__(self):
        return f"{self.user.email} at {self.login_at}"


class UserSession(models.Model):
    """Active refresh-token sessions (device tracking + revoke)."""

    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sessions")
    refresh_token_hash = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=500, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)
    is_revoked = models.BooleanField(default=False)

    class Meta:
        db_table = "user_sessions"
        ordering = ["-last_seen"]
        indexes = [
            models.Index(
                fields=["user_id", "is_revoked", "-last_seen"],
                name="sessions_user_idx",
            ),
        ]

    def __str__(self):
        return f"Session #{self.id} for {self.user.email}"

