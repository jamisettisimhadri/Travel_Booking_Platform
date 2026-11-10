from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('travel_user', '0005_user_accommodation_preferences_user_budget_range_and_more'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='user',
            index=models.Index(fields=['phone_number'], name='users_phone_idx'),
        ),
        migrations.AddIndex(
            model_name='user',
            index=models.Index(fields=['role'], name='users_role_idx'),
        ),
        migrations.AddIndex(
            model_name='loginhistory',
            index=models.Index(fields=['user_id', '-login_at'], name='login_history_idx'),
        ),
        migrations.AddIndex(
            model_name='usersession',
            index=models.Index(fields=['user_id', 'is_revoked', '-last_seen'], name='sessions_user_idx'),
        ),
        migrations.AddIndex(
            model_name='wishlistitem',
            index=models.Index(fields=['user_id', 'service_type', '-created_at'], name='wishlist_user_type_idx'),
        ),
        migrations.AddIndex(
            model_name='savedtraveller',
            index=models.Index(fields=['user_id', 'full_name'], name='traveller_user_idx'),
        ),
        migrations.AddIndex(
            model_name='paymentmethod',
            index=models.Index(fields=['user_id', '-is_default'], name='payment_user_idx'),
        ),
    ]
