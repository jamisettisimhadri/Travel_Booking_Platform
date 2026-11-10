from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('travel_notifications', '0001_initial'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='emailnotification',
            index=models.Index(fields=['status', '-created_at'], name='email_status_created_idx'),
        ),
        migrations.AddIndex(
            model_name='emailnotification',
            index=models.Index(fields=['notification_type', '-created_at'], name='email_type_created_idx'),
        ),
        migrations.AddIndex(
            model_name='emailnotification',
            index=models.Index(fields=['booking_id', 'notification_type'], name='email_booking_type_idx'),
        ),
    ]
