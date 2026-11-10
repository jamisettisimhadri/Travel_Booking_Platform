# Tripway — Automatic Booking Confirmation Email

Implemented (reused, no duplicates): `travel_notifications` app (EmailNotification log, services, Celery tasks, ReportLab PDF) + `travel_services.Booking`.

## Flow
Booking create (`POST /api/bookings/`) → `PENDING` → `notify_new_booking_async` (on_commit) → pending/partner/admin logs.
Payment verified (`POST /api/notifications/bookings/<id>/pay/` success, sandbox or HMAC webhook) → `select_for_update + atomic → PAID/confirmed` → `notify_payment_success_async` (on_commit) → `payment_successful + booking_confirmed` customer emails (PDF attached) + partner/admin. Failed/cancelled never emit `booking_confirmed`.

## Email content
- Branded HTML (`templates/emails/base_email.html`, `booking_confirmed.html`, `_summary.html`): logo, `Hi {{customer_name}}`, confirmation message, Booking ID/reference, booking & travel dates/destination, service label, passengers, subtotal/taxes/fees/total, `payment_status`, cancellation policy, ticket/verify links, `support@tripway.example / +1 (800) 412-TREK`.
- Subject (updated): `Your Tripway Booking is Confirmed! – Booking ID: [BOOKING_ID]` (`services.SUBJECTS`).
- PDF ticket (`pdf.py` branded ReportLab + QR `verification_token`): Booking ID, customer, itinerary, payment, branding. Attached as `Tripway-Booking-<REF>.pdf` to confirmed/payment emails. Download: `GET /api/notifications/bookings/<id>/ticket/` + `/invoice/` (owner/admin only) and `/booking/ticket/<uuid>/`.

## SMTP config (env only, never hardcode)
`.env` (ignored by git):
```
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_HOST_USER=simhadrijamisetti@gmail.com
EMAIL_HOST_PASSWORD=<16-char Gmail App Password>
EMAIL_USE_TLS=true
DEFAULT_FROM_EMAIL=simhadrijamisetti@gmail.com
```
Gmail: enable 2-Step Verification → Google Account > Security > App passwords → use the 16-char password (not login password). Leave `EMAIL_HOST` empty for local console backend. `.env.example` documents Brevo/SendGrid/SES prod options.

## Guarantees
- After-commit async (Celery eager locally, worker in prod); booking never depends on SMTP.
- `dedupe_key=booking:<id>:<type>:<email>` unique — repeat callbacks return existing `SENT`, never duplicate.
- Every attempt logged in `email_notifications` (QUEUED→SENT/FAILED + error + retry_count); admin Retry API. Failure only marks log; booking stays `PAID/confirmed`.
- Partner/admin copies included; partner sees only own; admin sees logs + retry.

## My Bookings
`dashboard.html` + `profile.html`: confirmation status (`status`/`payment_status`), Booking ID (`booking_reference`), Download Ticket (`ticket_download_url`/`ticket_url`), amount, dates — via `BookingSerializer` (`invoice_download_url` included).

## Test results (console backend, eager Celery)
- Success payment → `booking_confirmed SENT` subject `Your Tripway Booking is Confirmed! – Booking ID: TW-…`, `confirmation_email_sent=True`, PDF attached, `GET ticket/ 200 application/pdf`.
- Failed payment → `payment_failed + booking_pending` only, no confirmation.
- Pending (unpaid create) → `booking_pending` only.
- Duplicate callback → “already confirmed”, confirmed `SENT` count stays 1.
- Invalid recipient → log `FAILED … Invalid recipient`, booking unaffected.
