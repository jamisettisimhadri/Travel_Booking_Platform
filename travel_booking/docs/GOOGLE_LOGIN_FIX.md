# Google "Continue with Google" — fix

## What was wrong
Console (verified live on `/login/`):
```
[GSI_LOGGER]: The given origin is not allowed for the given client ID.
GET https://accounts.google.com/gsi/button?...&client_id=4941…usercontent.com 400
```
Cause: OAuth client `494148256227-4eevrl2dtmj6nq0p0r2icdso9r944g49` has no Authorized JavaScript origin for `http://127.0.0.1:8000`. This is Google Cloud Console config — no code can allowlist an origin for you. The button iframe fails with 400 and the fallback was hidden, leaving users stuck.

## Code fix (applied)
- `travel_user/templates/login.html`: `initialize({ error_callback })` — on `invalid_client`/origin error the fallback “Continue with Google” (then email/OTP) stays visible and the user gets a clear toast instead of a blank broken iframe.
- Backend `GoogleLoginView` (`travel_user/views.py`) already verifies the credential with `id_token.verify_oauth2_token(..., GOOGLE_CLIENT_ID)`, links/creates by email, and returns JWT — no change needed (verified invalid tokens return 401, not 500).

## You must do this in Google Cloud Console (one-time, ~1 min)
1. console.cloud.google.com → APIs & Services → Credentials → OAuth client `494148256227-4eevrl2dtmj6nq0p0r2icdso9r944g49.apps.googleusercontent.com` (Web application).
2. **Authorized JavaScript origins** → Add:
   - `http://127.0.0.1:8000`
   - `http://localhost:8000`
3. (If using a domain) **Authorized redirect URIs** → add `https://your-domain/login/` and origins `https://your-domain`.
4. Save → wait 1–5 minutes → hard-refresh (`Ctrl+Shift+R`) `/login/` → click Continue with Google.

Local alternative without Console: use email/password or OTP (fully working).

## Verify
- After adding origins: console no longer shows `GSI_LOGGER origin not allowed`; Google button renders and popup returns a credential; backend returns JWT and redirects by role (`vendor → /vendor-dashboard/`, `admin → /admin-dashboard/`, else `/dashboard/`), honoring `?next=`.
- Before adding origins: button shows toast and email/OTP path remains available (by design).
