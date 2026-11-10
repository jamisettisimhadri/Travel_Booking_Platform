from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('travel_services', '0006_alter_hotelservice_options_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='hotelservice',
            name='metadata',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
