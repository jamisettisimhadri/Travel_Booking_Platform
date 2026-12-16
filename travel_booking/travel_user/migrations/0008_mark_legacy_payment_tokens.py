from django.db import migrations


def mark_legacy_tokens(apps, schema_editor):
    """Mark locally-hashed tokens that were never valid Razorpay tokens.

    The old profile form created ``tok_<sha256>`` values from the raw PAN. They
    cannot be used by Razorpay, so they are kept for audit but hidden from the
    saved-card API and never sent to the provider.
    """
    PaymentMethod = apps.get_model("travel_user", "PaymentMethod")
    PaymentMethod.objects.filter(provider_token__startswith="tok_").update(
        provider="legacy-local",
        token_status="invalid",
        is_default=False,
    )


def unmark_legacy_tokens(apps, schema_editor):
    PaymentMethod = apps.get_model("travel_user", "PaymentMethod")
    PaymentMethod.objects.filter(provider="legacy-local").update(
        provider="razorpay",
        token_status="active",
    )


class Migration(migrations.Migration):

    dependencies = [
        ("travel_user", "0007_paymentmethod_card_id_paymentmethod_provider_and_more"),
    ]

    operations = [
        migrations.RunPython(mark_legacy_tokens, unmark_legacy_tokens),
    ]
