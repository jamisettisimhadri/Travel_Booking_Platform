# Google Login Blank White Popup (`/gsi/transform`) — fix

## Root cause
Two independent breaks, both verified live on `http://127.0.0.1:8000/login/`:

1. **COOP severed the popup:** Django 5.x defaults `SECURE_CROSS_ORIGIN_OPENER_POLICY=same-origin`. GIS popup loses `window.opener` → credential never returns → blank white `/gsi/transform` page.
2. **Origin not authorized (still required):** `[GSI_LOGGER]: The given origin is not allowed for the given client ID` for client `494148256227-…` from `http://127.0.0.1:8000`. The stack is Django templates at `:8000`, not React/Vite `:5173` — authorize the real origin (no code can allowlist for you).

No CSP is set (verified) — GIS `script-src/frame-src/connect-src` requirements are satisfied by the page loading `accounts.google.com/gsi/client` and `accounts.google.com/gsi/button`.

## Fixes (applied)
- `travel_booking/settings.py`: `SECURE_CROSS_ORIGIN_OPENER_POLICY=same-origin-allow-popups` (env-tunable). Preserves XSS protection; allows GIS popup `postMessage`. Verified `GET /login/` now returns this header.
- `travel_user/templates/login.html`: explicit `ux_mode:'popup'`, `error_callback` (cancel stays silent; `invalid_client` → fallback toast), `moment_callback` (dismiss handling), `googleCredentialHandled` dedup guard + reset on failure. Single GIS implementation reused (no second impl). Fallback button + email/OTP preserved.

## Still required (one-time, ~1 min)
Google Cloud Console → Credentials → OAuth client `494148256227-4eevrl2dtmj6nq0p0r2icdso9r944g49` (Web):
- Authorized JavaScript origins: `http://127.0.0.1:8000`, `http://localhost:8000` (+ production `https://your-domain`; add `http://localhost:5173` only if you actually serve a Vite dev frontend).
- If redirect mode is ever used: Authorized redirect URIs `https://your-domain/login/`.
Save → wait 1–5 min → `Ctrl+Shift+R`.

## Test results
- `manage.py check` clean; `GET /login/` COOP `same-origin-allow-popups`, CSP none.
- Page loads: GIS initialized, button rendered.
- Backend `POST /api/auth/google-login/`: missing token 400, invalid token 401 (verified signature/audience/issuer/expiry via `verify_oauth2_token`; creates/links by email; returns JWT + `?next=`/role redirect).
- Interactive picker (account selection → credential → Django 200 → dashboard) requires the Console origin step above; without it the new error path keeps email/OTP usable by design. Do not claim full picker success until origins are added.
