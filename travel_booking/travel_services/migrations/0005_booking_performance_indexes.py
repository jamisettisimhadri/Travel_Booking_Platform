from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('travel_services', '0004_alter_booking_service_type'),
        ('travel_user', '0005_user_accommodation_preferences_user_budget_range_and_more'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='booking',
            index=models.Index(fields=['user_id', '-created_at'], name='bookings_user_created_idx'),
        ),
        migrations.AddIndex(
            model_name='booking',
            index=models.Index(fields=['status', 'payment_status', 'created_at'], name='bookings_status_pay_idx'),
        ),
        migrations.AddIndex(
            model_name='booking',
            index=models.Index(fields=['payment_status', 'travel_date'], name='bookings_pay_travel_idx'),
        ),
        migrations.AddIndex(
            model_name='booking',
            index=models.Index(fields=['partner_id', '-created_at'], name='bookings_partner_created_idx'),
        ),
        migrations.AddIndex(
            model_name='hotelservice',
            index=models.Index(fields=['vendor_id', 'room_price'], name='hotel_vendor_price_idx'),
        ),
        migrations.AddIndex(
            model_name='flightservice',
            index=models.Index(fields=['departure_datetime'], name='flight_departure_idx'),
        ),
        migrations.AddIndex(
            model_name='trainservice',
            index=models.Index(fields=['departure_datetime'], name='train_departure_idx'),
        ),
        migrations.AddIndex(
            model_name='busservice',
            index=models.Index(fields=['departure_datetime'], name='bus_departure_idx'),
        ),
        migrations.AddIndex(
            model_name='serviceprovider',
            index=models.Index(fields=['type_of_business'], name='provider_type_idx'),
        ),
    ]
