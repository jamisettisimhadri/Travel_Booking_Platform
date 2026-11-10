import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('travel_user', '0003_user_otp_channel'),
    ]

    operations = [
        migrations.CreateModel(
            name='Vendor',
            fields=[
                ('id', models.AutoField(primary_key=True, serialize=False)),
                ('owner_name', models.CharField(max_length=150)),
                ('email', models.EmailField(max_length=254, unique=True)),
                ('phone', models.CharField(max_length=20)),
                ('password_hash', models.CharField(max_length=255)),
                ('business_name', models.CharField(max_length=200)),
                ('business_type', models.CharField(max_length=100)),
                ('business_description', models.TextField(blank=True, default='')),
                ('business_email', models.EmailField(blank=True, default='', max_length=254)),
                ('business_phone', models.CharField(blank=True, default='', max_length=20)),
                ('website', models.URLField(blank=True, default='', max_length=255)),
                ('country', models.CharField(default='India', max_length=100)),
                ('state', models.CharField(blank=True, default='', max_length=100)),
                ('city', models.CharField(blank=True, default='', max_length=100)),
                ('business_address', models.TextField()),
                ('pin_code', models.CharField(blank=True, default='', max_length=20)),
                ('bank_holder_name', models.CharField(blank=True, default='', max_length=150)),
                ('bank_name', models.CharField(blank=True, default='', max_length=150)),
                ('account_number', models.CharField(blank=True, default='', max_length=50)),
                ('ifsc_code', models.CharField(blank=True, default='', max_length=30)),
                ('upi_id', models.CharField(blank=True, default='', max_length=100)),
                ('application_status', models.CharField(default='PENDING', max_length=50)),
                ('account_status', models.CharField(default='INACTIVE', max_length=50)),
                ('vendor_verified', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='vendors', to='travel_user.user')),
            ],
            options={
                'db_table': 'vendors',
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='VendorDocuments',
            fields=[
                ('id', models.AutoField(primary_key=True, serialize=False)),
                ('document_type', models.CharField(max_length=100)),
                ('file_path', models.CharField(blank=True, default='', max_length=255)),
                ('file_name', models.CharField(blank=True, default='', max_length=255)),
                ('verification_status', models.CharField(default='PENDING', max_length=50)),
                ('uploaded_at', models.DateTimeField(auto_now_add=True)),
                ('vendor', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='documents', to='travel_user.vendor')),
            ],
            options={
                'db_table': 'vendor_documents',
                'ordering': ['-uploaded_at'],
            },
        ),
        migrations.CreateModel(
            name='VendorApplications',
            fields=[
                ('id', models.AutoField(primary_key=True, serialize=False)),
                ('application_number', models.CharField(max_length=50, unique=True)),
                ('application_status', models.CharField(default='PENDING', max_length=50)),
                ('admin_comments', models.TextField(blank=True, default='')),
                ('rejection_reason', models.TextField(blank=True, default='')),
                ('submitted_at', models.DateTimeField(auto_now_add=True)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('approved_by', models.CharField(blank=True, default='', max_length=100)),
                ('vendor', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='applications', to='travel_user.vendor')),
            ],
            options={
                'db_table': 'vendor_applications',
                'ordering': ['-submitted_at'],
            },
        ),
    ]

