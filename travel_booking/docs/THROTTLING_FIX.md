# Tripway — HTTP 429 Throttling Fix

## Symptom
`GET` APIs returned:
```json
{"detail": "Request was throttled. Expected available in 3319 seconds."}
```
HTTP 429 with ~55 minute wait.

## Source identification (Requirement 1–4)
- **Source: Django REST Framework throttling** (not Nginx, not middleware, not external API).
  - Nginx: dev runs `manage.py runserver` (no Nginx). Prod `deploy/nginx/tripway.conf` has no `limit_req`.
  - Middleware (`travel_booking/middleware.py`): only sets `X-Response-Time-ms`.
  - External APIs (Twilio/Google): no such message; DRF default detail text matches exactly.
  - Verified by logging + reproduction: DRF `Throttled` exception from `travel_booking/throttling.py` scopes.

- **Exact endpoints & limits that produced `Expected available in 3600 seconds`:**
  - `GET /api/search/` — `SearchThrottle(AnonRateThrottle, scope=search, 120/hour, keyed by IP)`. Reproduced: 429 at request #120. All localhost users share `127.0.0.1` bucket.
  - `GET /api/bookings/` — `BookingThrottle(UserRateThrottle, scope=booking, 30/hour)` applied to **both GET list and POST create**. Reproduced: 429 at #31. Browsing My Bookings burned the create budget.
  - `GET /api/profile/` — `ProfileThrottle(UserRateThrottle, scope=profile, 120/hour)` for GET + PATCH. Reproduced: 429 at #121.

- **User vs anonymous (Req 7):**
  - `AnonRateThrottle` keys by IP (`X-Forwarded-For`/`REMOTE_ADDR`); `UserRateThrottle` keys by `user_id` (or IP if anon). `SearchThrottle` was Anon-only → authenticated users still counted by shared IP, starving everyone on NAT/`127.0.0.1`. `DEFAULT_THROTTLE_CLASSES=(Anon,User)` globally double-counted views without explicit throttles.

- **Frontend amplification (Req 4–6):**
  - `notifications.js` `syncProfile()` nulled `profileSyncPromise` **before** `updateProfile→emitUserUpdated`, so the header's `tripway:user-updated` listener re-entered `syncProfile()` → new request → emit → loop. Header `syncAuth()` also did `syncProfile().then(syncAuth)` → second loop. Dashboard added a third `syncProfile()`. Page open = unbounded `/api/profile/` calls.
  - `home.html` search: 180ms debounce, no abort, no dedup, fires on every keystroke (typing “Patagonia” ≈ 8 `/api/search/` calls). No min-length guard.
  - Dashboard `/api/bookings/` called once per load (no polling) — fine once the shared 30/hour bucket is split.

## Fix (Root cause first, not blanket increases — Req 8–12)
**Backend:**
- `travel_booking/throttling.py` rewritten: `SearchThrottle` → `ScopedRateThrottle` (user-if-auth else IP); split `BookingListThrottle` (`booking_list`, read) vs `BookingCreateThrottle` (`booking_create`, strict POST); split `ProfileReadThrottle` vs `ProfileWriteThrottle`; all log throttled attempts (`scope/method/path/user/ip`).
- `travel_booking/settings.py`: removed global `DEFAULT_THROTTLE_CLASSES` (each view declares its own); rates env-tuned: `auth 20/h` (strict keep), `search 600/h`, `booking_list 300/h`, `booking_create 30/h` (strict keep), `payment 20/h` (strict keep), `profile_read 600/h`, `profile_write 120/h`; added `EXCEPTION_HANDLER=tripway_exception_handler`.
- `travel_booking/exceptions.py` (new): 429 body now `{detail, retry_after_seconds, code:"throttled"}` + `Retry-After` header. External provider limits untouched.
- `travel_booking/middleware.py`: logs `Throttled API request: METHOD PATH ip=… user=… retry_after=…` on every 429.
- `travel_user/views.py`: `BookingListCreateAPI.get_throttles()`/`ProfileAPI.get_throttles()` switch on `request.method`; added explicit `AuthThrottle` to `VendorRegisterAPI`, `VerifyOTPAPI`, `ResetPasswordAPI`, `SendOTPAPI`, `GoogleLoginView`, `AdminLoginAPI` (previously relied on removed global).
- `travel_notifications/views.py`: cancel/reschedule scope → `booking_create` (strict).
- `.env.example` documents new rates.

**Frontend:**
- `notifications.js` `syncProfile`: claims `profileSyncPromise` before async hop, 30s cooldown (`PROFILE_SYNC_COOLDOWN_MS`), `force` bypass. Breaks the emit loop.
- `partials/global_header.html`: `syncAuth(forceRefresh)` — DB refresh only on page load (`syncAuth(true)`), never on `user-updated`/storage (render-only). Removed `syncProfile().then(syncAuth)` recursion.
- `dashboard.html`: `syncProfile({force:false})` (cooldown no-op; header already fetched).
- `home.html` search: 500ms debounce (was 180ms), `AbortController` cancel in-flight, same-term dedup, min-length 2.

Auth/booking/payment/DB functionality preserved; no middleware/Nginx throttle added.

## Files modified
- `travel_booking/throttling.py` (rewritten)
- `travel_booking/settings.py` (throttle rates, removed global defaults, exception handler)
- `travel_booking/exceptions.py` (new)
- `travel_booking/middleware.py` (429 logging)
- `travel_user/views.py` (method-aware throttles, auth throttles on OTP/reset/Google/admin/vendor)
- `travel_notifications/views.py` (scope rename to `booking_create`)
- `travel_user/static/js/notifications.js` (sync cooldown + re-entrancy guard)
- `travel_user/templates/partials/global_header.html` (no loop)
- `travel_user/templates/dashboard.html` (non-forced sync)
- `travel_user/templates/home.html` (debounce/abort/min-length/dedup)
- `.env.example`

## Test results (after `cache.clear()`, `travel/Scripts/python.exe`, Django test Client)
- `manage.py check` → no issues.
- `GET /api/bookings/` ×50 → all 200 (was 429 at #31).
- `GET /api/profile/` ×150 → all 200 (was 429 at #121).
- `GET /api/search/` ×150 anon → all 200 (was 429 at #120).
- `POST /api/auth/login/` ×25 bad creds → 401×20 then 429 with `Retry-After` (auth strict **kept**).
- `POST /api/bookings/` ×35 → 429 at #31 with `{detail, retry_after_seconds:3599, code:throttled}`, `Retry-After:3599` (create strict **kept**).
- Functional: create `TW-20261106-520E97CA` 201 → pay 200 confirmed → list 200 → profile 200 → search 200 → health 200 ok.

Restart required: `manage.py runserver` picks up new throttles on next launch. If still seeing 429s from prior bucket, `cache.clear()` (LocMem) or wait out the hour; Redis in prod: bump `CACHE_LISTINGS_VERSION` or `FLUSHDB`.
