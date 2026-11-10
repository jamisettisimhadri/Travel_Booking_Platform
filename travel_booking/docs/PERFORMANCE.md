# Tripway — Performance, High-Traffic & Server Optimization

Implemented on top of the existing Tripway Travel Booking Platform (Django 5.2.18 + DRF + MySQL/MariaDB on Windows, `127.0.0.1:8000`). No rebuild, no schema deletions, no duplicate booking systems. All changes reuse existing models/APIs.

## What was inspected first
- `travel_booking/settings.py`, `travel_booking/urls.py`, `travel_booking/__init__.py`
- `travel_user/urls.py`, `travel_user/views.py` (BookingListCreateAPI, LoginAPI, RegisterAPI, ProfileAPI), `travel_user/models.py`, `travel_user/serializers.py`
- `travel_services/views.py` (SearchAPI), `travel_services/models.py` (Booking, Hotel/Flight/Train/Bus services)
- `travel_notifications/views.py` + `services.py` + `models.py` (EmailNotification, dedupe_key)
- Live DB: charset `utf8mb4/utf8mb4_unicode_ci`, existing indexes, pip freeze (Django, DRF, SimpleJWT, Pillow, ReportLab, etc.)
- Prior stage already added: DB indexes (migrations 0005/0006/0002), Redis/Celery/Gunicorn/Locust packages installed.

## What changed per stage

### 1. Server performance (queries, pagination, response size)
- **Bookings list** (`GET /api/bookings/`): now `select_related("partner","partner__user","user")` + `order_by("-created_at")` (uses `bookings_user_created_idx`), optional `?status=` filter, paginated via `StandardPagination` (20/page, max 100). Backwards-compatible: top-level `bookings` array preserved + `count/next/previous`.
- **Search** (`GET /api/search/`): already `select_related` + sliced `[:40]/[:20]`; added Redis/LocMem cache (see §2) + throttle (§5). Response headers `X-Cache: HIT/MISS`, `X-Response-Time-ms` middleware.
- **Admin email logs / vendor logs**: already `select_related("booking")`; kept slice 200 + total count (acceptable for ops; add pagination when volume grows).
- **Slow-request guard**: `RequestTimingMiddleware` adds `X-Response-Time-ms` and logs `Slow API request` when `>= SLOW_QUERY_MS` (default 500ms).

### 2. Redis integration (cache public data only)
- Packages: `redis 8.1.0`, `django-redis 7.0.0` (already present).
- Settings: `CACHES` uses `django_redis.cache.RedisCache` when `REDIS_URL`/`CELERY_BROKER_URL` is set, else `LocMemCache` fallback (same API, works on Windows without Redis).
- TTLs via env: `CACHE_DEFAULT_TIMEOUT=300`, `CACHE_LISTINGS_TTL=600` (10m), `CACHE_SEARCH_TTL=300` (5m), `CACHE_VENUE_TTL=900`, `CACHE_LISTINGS_VERSION=v1` (bump to flush stale data).
- Cached: **SearchAPI** results (`travel_services/cache_utils.py`: `get_search`/`set_search`, key `tripway:search:v1:<md5>`, TTL 300s). **Listings helpers** (`get_listings`/`set_listings`, `invalidate_listings`) ready for venue/hotel/trek/car listings.
- **Explicitly NOT cached**: live availability (`available_rooms`/`total_seats`), payment status, auth tokens, profile/personal data.

### 3. Celery background tasks (email, PDF, reminders)
- Packages: `celery 5.7.0` (+ kombu/amqp/billiard) already installed.
- New: `travel_booking/celery.py` (app autodiscover), `travel_booking/__init__.py` imports app.
- Settings: `CELERY_BROKER_URL`/`CELERY_RESULT_BACKEND` (env, default `redis://127.0.0.1:6379/0`), `CELERY_TASK_ALWAYS_EAGER=true` when no Redis (dev inline), `false` in prod/Docker. `ACK_LATE`, `REJECT_ON_WORKER_LOST`, `PREFETCH_MULTIPLIER=1`, soft/hard limits 120/180s, beat schedule (daily reminders, hourly retry, 15-min expiry).
- Tasks (`travel_notifications/tasks.py`): `send_single_notification` (max_retries 5, backoff 60→600s), `notify_new_booking_async`, `notify_payment_success_async`, `notify_generic_async` (cancel/reschedule/refund/failure), `send_trip_reminders`, `retry_failed_emails_task` (bounded 50), `expire_pending_bookings`.
- Orchestration (`services.py`): sync `send_notification` unchanged (still writes `EmailNotification` before SMTP, dedupe via `dedupe_key`). New `notify_*_async` helpers dispatch via `transaction.on_commit` → `task.delay()`, with inline fallback. Booking success never depends on email.

### 4. MySQL optimization
- Indexes (migrations already applied): `bookings (user_id,-created_at)`, `(status,payment_status,created_at)`, `(payment_status,travel_date)`, `(partner_id,-created_at)`; hotel `(vendor_id,room_price)`; flight/train/bus `departure_datetime`; provider `type_of_business`; users `phone_number`, `role`; login_history `(user_id,-login_at)`; sessions `(user_id,is_revoked,-last_seen)`; wishlist `(user_id,service_type,-created_at)`; travellers `(user_id,full_name)`; payments `(user_id,-is_default)`; email `(status,-created_at)`, `(type,-created_at)`, `(booking_id,type)`.
- Connection reuse: `CONN_MAX_AGE=60` (env `DB_CONN_MAX_AGE`), `CONN_HEALTH_CHECKS=True`, timeouts `connect 10s / read 30s / write 30s` (env `DB_*_TIMEOUT`).
- Slow log: `deploy/mysql/my.cnf` (`long_query_time=1`, `slow_query_log`), ops notes in `docs/DEPLOY.md`.
- Transactions: booking create + payment/cancel/reschedule use `transaction.atomic()` + `select_for_update()` (see §6).

### 5. API rate limiting (HTTP 429)
- DRF throttling enabled globally (`DEFAULT_THROTTLE_CLASSES`, rates in settings). Env-tunable: `THROTTLE_AUTH=20/hour`, `THROTTLE_SEARCH=120/hour`, `THROTTLE_BOOKING=30/hour`, `THROTTLE_PAYMENT=20/hour`, `THROTTLE_PROFILE=120/hour`, `THROTTLE_ANON=300/hour`, `THROTTLE_USER=1000/hour`.
- Applied: SearchAPI (search), BookingListCreateAPI + Cancel/Reschedule (booking), BookingPaymentAPI (payment), Login/Register (auth), ProfileAPI (profile). Verified: 25 login attempts → 401×20 then 429.

### 6. Booking & payment concurrency protection
- Booking create: `transaction.atomic()` + `select_for_update()` on `HotelService`/`FlightService` to decrement `available_rooms`/`total_seats` atomically; returns `409` if insufficient. `Idempotency-Key` header (or `idempotency_key` field) cached 24h (`BOOKING_IDEMPOTENCY_TTL`); duplicate returns original booking (`deduplicated: true`).
- Payment (`BookingPaymentAPI`): `select_for_update()` + atomic; already-PAID returns "already confirmed" (idempotent webhook). HMAC `X-Payment-Signature` still required in prod (`PAYMENT_GATEWAY!=sandbox`).
- Cancel/Reschedule: `select_for_update()` + atomic + async email.
- Booking expiry: `expire_pending_bookings` task cancels `pending/PENDING` older than `BOOKING_EXPIRE_MINUTES=30`.

### 7. Image & file optimization
- Profile photos: `ProfileSerializer.validate_profile_photo` (JPG/PNG ≤5MB) + `User.save()` Pillow hook (resize to 512×512, JPEG q80). `FILE_UPLOAD_MAX_MEMORY_SIZE=5MB`, `DATA_UPLOAD_MAX_MEMORY_SIZE=10MB`.
- PDFs: still generated on demand in email/tasks; CDN/S3 hooks in settings (`STORAGE_BACKEND`, `AWS_*`, `CDN_BASE_URL`) — switch to `django-storages` S3 in prod by uncommenting in `requirements.txt`.

### 8. Security optimization
- Auth throttle (brute-force), HMAC webhook, owner/admin checks unchanged (`_is_owner_or_admin`), vendor scoping (`VendorEmailLogListAPI` ownership filter), admin RBAC (`_is_admin`).
- Secrets: all via env (see `.env.example`); `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, DB, email, payment, AWS — never hardcoded.
- CORS: `CORS_ALLOWED_ORIGINS` env, `CORS_ALLOW_CREDENTIALS=True`. HTTPS/HSTS enforced when `DEBUG=false` (`SECURE_SSL_REDIRECT`, `SESSION/CSRF_COOKIE_SECURE`, HSTS 1y).
- File validation as above.

### 9. Server monitoring
- `GET /api/health/` (`travel_booking/monitoring.py`): checks DB (`SELECT 1`), cache ping, Celery broker (or eager), plus `cpu_percent`/`ram_percent`/`ram_used_mb` when `psutil` is installed. Returns 200/503. `GET /api/metrics/` (counts only: users/bookings/emails sent/failed) + system stats.
- Structured `LOGGING` to console (timestamp | level | name | message), `django.db.backends` at `DB_LOG_LEVEL=WARNING` (set to `DEBUG` to see ORM SQL), slow-API warnings via middleware.

### 10. Load testing (Locust)
- `locustfile.py`: `TravellerUser` (homepage, search, profile, bookings, create booking), `AnonymousUser` (homepage + search via cache), `LoginUser` (throttle). Progressive usage documented; **no capacity claims without results** — measure `avg/p95/p99/RPS/error%` from Locust UI/CSV. Uses `LOCUST_EMAIL`/`LOCUST_PASSWORD` test accounts.

### 11. Production deployment preparation
- `requirements.txt` (pinned), `deploy/nginx/tripway.conf` (HTTP→HTTPS, static/media, health no-log, proxy timeouts), `deploy/gunicorn/gunicorn.conf.py` (workers/threads via env, preload, logs), `deploy/systemd/tripway-celery.service` + `tripway-celery-beat.service`, `deploy/docker-compose.yml` (db/redis/web/celery/beat, utf8mb4, max_connections 200), `deploy/mysql/my.cnf`, `deploy/backup-db.ps1` (Windows) — see `docs/DEPLOY.md` for Linux steps. Local Windows dev still via `manage.py runserver`.

### 12. Environment configuration
- `.env.example` updated with every new variable (Redis/Celery, cache TTLs, DB pooling/timeouts, throttles, booking expiry, CORS/HSTS, Gunicorn, storage/CDN). Real `.env` never committed.

## Files modified / created
**Modified**: `travel_booking/settings.py` (cache/Celery/DRF/DB/logging/security), `travel_booking/__init__.py`, `travel_booking/urls.py`, `travel_services/views.py`, `travel_user/views.py`, `travel_user/models.py`, `travel_notifications/services.py`, `travel_notifications/views.py`, `.env.example`, `requirements.txt` (new), migrations already applied (0005/0006/0002).
**Created**: `travel_booking/celery.py`, `travel_booking/throttling.py`, `travel_booking/pagination.py`, `travel_booking/monitoring.py`, `travel_booking/middleware.py`, `travel_services/cache_utils.py`, `travel_notifications/tasks.py`, `locustfile.py`, `deploy/` (nginx, gunicorn, systemd, docker-compose, mysql, backup), `docs/PERFORMANCE.md` (this file), `docs/DEPLOY.md`.

## Tests run (Windows, `travel/Scripts/python.exe`)
- `manage.py check` → `System check identified no issues (0 silenced).`
- API smoke (Django test Client): `/api/search/` 200 (5 queries, `X-Cache: MISS`→`HIT`), `/api/profile/` 200 (1 query), `/api/bookings/?page=1&page_size=5` 200 (3 queries, `count=7`, 5 items — paginated, backwards-compatible), `/api/health/` 200 (`ok`, DB/cache/eager ok, CPU/RAM present), `/api/metrics/` 200.
- Throttle: 25 login POSTs → 401×20, then 429 (limit 20/hour).
- Booking idempotency: `POST /api/bookings/` with `Idempotency-Key: test-key-001` → 201 `TW-20261106-…`; retry same key → 200 `deduplicated: true`, same ref. 3 email logs created via Celery eager task.
- Payment idempotency: pay → 200 confirmed; pay again → 200 "already confirmed".
- No destructive tests on real bookings/payments; test booking `TW-20261106-556742A6` (Perf test lodge) was paid in sandbox and can be deleted from DB if desired.

## Problems remaining / next steps
- Redis not installed locally → LocMem fallback in use. For real Redis validation, install `redis-server`/`redis-cli` (or Docker) and set `REDIS_URL=redis://127.0.0.1:6379/0`, `CELERY_TASK_ALWAYS_EAGER=false`.
- Locust runs not yet executed against a running server (script ready; run progressive 50→1000 and collect CSV before claiming capacity).
- No S3/CDN yet (placeholders ready); no Sentry/Prometheus (add `sentry-sdk` when ready).
- Vendor table raw-SQL warning in logs (`ensure_vendor_tables` MySQL syntax) is pre-existing and unrelated to this stage.

## How to run
**Windows dev (existing env):**
```
cd C:\360prt\traveling_booking_platform\code\travel_booking
python manage.py migrate
python manage.py runserver 127.0.0.1:8000 --noreload
# Optional Celery (needs Redis):
celery -A travel_booking worker --loglevel=INFO
celery -A travel_booking beat --loglevel=INFO
```
**Load test:**
```
locust -f locustfile.py --host http://127.0.0.1:8000 --users 50 --spawn-rate 5 --run-time 2m --headless -L WARNING
```
**Health:** `GET /api/health/` and `GET /api/metrics/`
