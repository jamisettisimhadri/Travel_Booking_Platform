from django.urls import path

from . import views

app_name = "travel_notifications"

urlpatterns = [
    path(
        "bookings/<int:booking_id>/pay/",
        views.BookingPaymentAPI.as_view(),
        name="booking_pay",
    ),
    path(
        "bookings/<int:booking_id>/pay/verify/",
        views.BookingPaymentVerifyAPI.as_view(),
        name="booking_pay_verify",
    ),
    path(
        "bookings/<int:booking_id>/pay/fail/",
        views.BookingPaymentFailAPI.as_view(),
        name="booking_pay_fail",
    ),
    path(
        "bookings/<int:booking_id>/cancel/",
        views.BookingCancelAPI.as_view(),
        name="booking_cancel",
    ),
    path(
        "bookings/<int:booking_id>/reschedule/",
        views.BookingRescheduleAPI.as_view(),
        name="booking_reschedule",
    ),
    path(
        "bookings/<int:booking_id>/refund/",
        views.BookingRefundAPI.as_view(),
        name="booking_refund",
    ),
    path(
        "bookings/<int:booking_id>/ticket/",
        views.BookingPDFAPI.as_view(),
        name="booking_ticket",
    ),
    path(
        "bookings/<int:booking_id>/invoice/",
        views.BookingInvoiceAPI.as_view(),
        name="booking_invoice",
    ),
    path("admin/emails/", views.AdminEmailLogListAPI.as_view(), name="admin_email_logs"),
    path(
        "admin/emails/<int:email_id>/retry/",
        views.AdminEmailLogRetryAPI.as_view(),
        name="admin_email_retry",
    ),
    path("vendor/emails/", views.VendorEmailLogListAPI.as_view(), name="vendor_email_logs"),
]
