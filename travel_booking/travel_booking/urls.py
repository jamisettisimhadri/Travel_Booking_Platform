"""
URL configuration for travel_booking project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from travel_user import views
from travel_notifications import views as notification_views
from travel_services.seat_views import BusSeatMapAPI, FlightSeatMapAPI
from travel_booking.monitoring import health_view, metrics_view

urlpatterns = [
    path('api/health/', health_view, name='api_health'),
    path('api/metrics/', metrics_view, name='api_metrics'),
    path('admin/', admin.site.urls),

    path('', views.home_view, name='index'),

    path('login/', views.login_view, name='login'),

    path('home/', views.home_view, name='home'),

    path('search-results/', views.search_results_view, name='search_results'),

    path('property/<str:pk>/', views.property_detail_view, name='property_detail'),

    path('profile/', views.profile_view, name='profile'),

    path('dashboard/', views.dashboard_view, name='dashboard'),

    path('visa/', views.visa_view, name='visa'),

    path('booking/', views.booking_view, name='booking'),

    path(
        'booking/verify/<uuid:token>/',
        notification_views.booking_verify_view,
        name='booking_verify',
    ),

    path(
        'booking/ticket/<uuid:token>/',
        notification_views.booking_ticket_view,
        name='booking_ticket_public',
    ),

    path(
        'booking/invoice/<uuid:token>/',
        notification_views.booking_invoice_view,
        name='booking_invoice_public',
    ),

    path('privacy-policy/', views.privacy_policy_view, name='privacy_policy'),

    path('terms-of-service/', views.terms_of_service_view, name='terms_of_service'),

    path('trust-security/', views.trust_security_view, name='trust_security'),

    path('vendor-register/', views.vendor_register_view, name='vendor_register'),

    path('vendor-application-status/', views.vendor_status_view, name='vendor_application_status'),

    path('vendor-dashboard/', views.vendor_dashboard_view, name='vendor_dashboard'),

    path('admin-login/', views.admin_dashboard_view, name='admin_login'),

    path('admin-dashboard/', views.admin_dashboard_view, name='admin_dashboard'),

    path('api/seats/flight/<int:pk>/', FlightSeatMapAPI.as_view(), name='flight_seat_map'),
    path('api/seats/bus/<int:pk>/', BusSeatMapAPI.as_view(), name='bus_seat_map'),
    path('api/', include('travel_user.urls')),
    path('api/notifications/', include('travel_notifications.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
