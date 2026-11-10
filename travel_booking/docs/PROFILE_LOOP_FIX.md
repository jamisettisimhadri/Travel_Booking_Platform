# Tripway — Infinite Profile Requests & Image Reload Loop Fix

## Logs evidence (user-supplied)
```
20:08:15–20:08:20 continuous requests (all 200):
GET /api/profile/ 200
GET /media/profile_photos/app_uTgGhMx.jpg?v=1793975514413 200
GET /media/profile_photos/app_uTgGhMx.jpg?v=1793975514414 200
```
Same photo, new `?v=` timestamp every time → browser cache never hits. Same `/api/profile/` every few ms → no dedup/cooldown.

## Root cause (actual files)
1. **Image timestamp loop** — `travel_user/static/js/notifications.js:655`:
   ```js
   img.src = url + '?v=' + Date.now();
   ```
   Every `setAvatar()` call built a brand-new URL. `renderHeaderUser()` calls `setAvatar` for 3+ elements (header, summary, preview, legacy), and `emitUserUpdated()` fires it on every sync. 1 profile sync = 3 image downloads, each uncacheable. Grep shows this is the only `Date.now` in image rendering (others are toast/timer/JWT-expiry — legitimate).

2. **Profile fetch storm** (vanilla-JS equivalent of React AuthContext/Header/Profile duplication):
   - `notifications.js` auto `syncProfile()` on DOMContentLoaded.
   - `partials/global_header.html` `syncAuth()->syncProfile()` (2nd caller, same page).
   - `dashboard.html` 3rd `syncProfile()` + `profile.html loadProfile()` did a **separate direct** `TripwayApi.request('/api/profile/')` bypassing dedup.
   - `syncProfile()` nulled the promise *before* `updateProfile→emitUserUpdated`, so the `tripway:user-updated` listener re-entered → new fetch → new emit → loop. Header `syncProfile().then(syncAuth)` added a second loop. `setAvatar` recreated `<img>` unconditionally (DOM churn).

There is no React in this repo (Django templates + vanilla JS). The fix applies the same principles: single shared state, single flight, stable deps, no render-triggered fetches.

## Fix
**`notifications.js`:**
- `setAvatar`: stable URL only (`img.src = url`), no timestamp; reuse existing `<img>`/initials when src unchanged (idempotent, `object-fit:cover` kept). New URL only when backend returns a new path after upload.
- `renderHeaderUser`: fingerprint (`displayName|initials|photo|role`) skip-when-unchanged.
- `TripwayApi.request`: in-flight GET dedup map (concurrent identical GETs → 1 HTTP); 429 → parse `Retry-After`/`retry_after_seconds`, throw `ApiError` with `retryAfterSeconds`, **never retry in a loop**; sync cooldown handles backoff.
- `syncProfile`: shared `lastFullProfile` retains the FULL `/api/profile/` payload (header uses normalized subset); single-flight + 30s cooldown; 429 backoff (no retry storm). `updateProfile` refreshes `lastFullProfile` on PATCH.

**`profile.html`:** `loadProfile()` now reuses `TripwayAuth.syncProfile({force:false})` (same HTTP request as header) instead of a second direct fetch; direct fetch only as empty-cache fallback. 429 shows wait message.

**`global_header.html` / `dashboard.html`:** header refresh only on page load (`syncAuth(true)`), render-only on `user-updated`/storage (loop broken); dashboard non-forced sync (cooldown no-op).

**Backend (defense-in-depth, throttling preserved):**
- `middleware.py` `CacheHeadersMiddleware`: `/media/profile_photos/*` → `Cache-Control: public, max-age=86400, immutable`; `GET /api/profile/` → `no-store, no-cache` (personal, never browser-cached). `ProfileAPI.get` verified single query (1 SELECT, no N+1).

## Before-after request counts (per authenticated page load, same logic)
| Page | Before | After |
|---|---|---|
| Homepage | 2× `/api/profile/` + 3× image (`?v=…` old/new/old) + emit-loop repeats | 1× `/api/profile/` + 0 new image (cache) or 1× (first view) |
| Dashboard | 3× profile + 3× image + bookings 1× | 1× profile (shared) + 0 image + bookings 1× |
| Profile page | 3× profile (sync + header + direct) + 3× image per `renderIdentity` | 1× profile (shared) + 0 image (stable, reused) |
| Re-render / navigation within 30s | new profile + new `?v=` image each time | 0+0 (cooldown + fingerprint skip) |
| After photo upload | new image (intended) | 1× new image with new stable path, header/summary/preview identical URL |

Backend verification (test Client): `GET /api/profile/` 200 in 1 query, `no-store`; `GET /media/profile_photos/*` 200 `immutable`; `GET /api/bookings/` ×50, `GET /api/search/` ×150, `GET /api/profile/` ×150 all 200 (no 429); login/create/payment strict still 429 with `Retry-After` (booking create → PAID → list/search/health 200).

## Files modified
- `travel_user/static/js/notifications.js` (`setAvatar`, `renderHeaderUser`, `request` dedup+429, `syncProfile`/`updateProfile`/`getFullProfile`)
- `travel_user/templates/profile.html` (`loadProfile` reuse)
- `travel_user/templates/partials/global_header.html`, `travel_user/templates/dashboard.html` (loop breaks)
- `travel_booking/middleware.py`, `travel_booking/settings.py` (cache headers, throttling from prior stage preserved)

Hard-refresh once (`Ctrl+Shift+R`) to evict old JS/images; thereafter profile photo downloads at most once per upload.
