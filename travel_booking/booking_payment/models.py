from django.db import models


class BookingPayment(models.Model):
    payment_id = models.AutoField(
        primary_key=True
    )

    user = models.ForeignKey(
        "travel_user.User",
        on_delete=models.CASCADE,
        related_name="booking_payments"
    )

    booking_id = models.IntegerField()

    booking_status = models.CharField(
        max_length=50
    )

    currency = models.CharField(
        max_length=10
    )

    utr_number = models.CharField(
        max_length=100,
        blank=True
    )

    payment_method = models.CharField(
        max_length=50
    )

    ifsc_code = models.CharField(
        max_length=20,
        blank=True
    )

    card_number = models.CharField(
        max_length=255,
        blank=True
    )

    bank_name = models.CharField(
        max_length=150,
        blank=True
    )

    giftcard = models.CharField(
        max_length=100,
        blank=True
    )

    coupons = models.CharField(
        max_length=255,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )
    from django.db import models


class BookingPayment(models.Model):

    PAYMENT_STATUS = [
        ("PENDING", "Pending"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
        ("REFUNDED", "Refunded"),
    ]

    payment_id = models.AutoField(primary_key=True)

    user = models.ForeignKey(
        "travel_user.User",
        on_delete=models.CASCADE,
        related_name="booking_payments"
    )

    booking_id = models.IntegerField()

    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    currency = models.CharField(
        max_length=10,
        default="INR"
    )

    payment_method = models.CharField(
        max_length=50,
        blank=True
    )

    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS,
        default="PENDING"
    )

    razorpay_order_id = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True
    )

    razorpay_payment_id = models.CharField(
        max_length=255,
        null=True,
        blank=True
    )

    utr_number = models.CharField(
        max_length=100,
        blank=True
    )

    bank_name = models.CharField(
        max_length=150,
        blank=True
    )

    coupons = models.CharField(
        max_length=255,
        blank=True
    )

    giftcard = models.CharField(
        max_length=100,
        blank=True
    )

    card_last4 = models.CharField(
        max_length=4,
        blank=True
    )

    booking_status = models.CharField(
        max_length=50,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "booking_payment"

    def __str__(self):
        return str(self.payment_id)

    class Meta:
        db_table = "booking_payment"

    def __str__(self):
        return str(self.payment_id)