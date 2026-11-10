# Tripway notifications

One toast component for the whole site. No `alert()`, no `confirm()`, no inline error paragraphs.

## Add it to a page

```django
{% load static %}
...
{% include 'partials/notifications.html' %}
```

Put the include once, in `<head>`. It loads `css/notifications.css` + `js/notifications.js`,
auto-creates the `#tw-toast-region` container, and forwards any Django
`messages` framework messages as toasts.

## Show a toast

```javascript
showNotification("Verified. Taking you to your dashboard...", "success");
showNotification("Invalid OTP", "error");
showNotification("Please enter your email", "warning");
showNotification("Processing your request...", "info");
```

Types: `success`, `error`, `warning`, `info` (also accepts `danger`/`failed` → `error`, `warn` → `warning`).

Options (third argument):

```javascript
showNotification("Saving changes...", "info", {
  title: "Please wait",   // bold heading line
  duration: 0             // 0 = stays until dismissed
});
```

Defaults: success 4000 ms, info 4500 ms, warning 5200 ms, error 6000 ms.
Max 4 cards visible; older ones are dropped. Repeating the same message + type
restarts its timer instead of stacking a duplicate. Toasts pause on hover/focus,
close on `Escape` or the ✕ button, and respect `prefers-reduced-motion`.

Named helpers:

```javascript
TripwayNotify.success("Profile updated.");
TripwayNotify.error("Payment failed.");
TripwayNotify.warning("Please verify your phone number.");
TripwayNotify.info("Booking cancelled.");
TripwayNotify.clearAll();
```

## Automatic toasts for API calls

`TripwayApi.request()` is a `fetch` wrapper that reads `message`, `detail`,
`error`, `errors`, `non_field_errors`, or the first field error from the JSON body.

```javascript
// Success body:  {"message": "OTP verified successfully"}
await TripwayApi.request("/api/auth/verify-otp/", {
  method: "POST",
  body: { identifier, otp }          // objects are JSON-encoded automatically
});
// -> success toast appears automatically

// Error body: {"message": "Invalid OTP"} with status 400
// -> error toast appears automatically, then it throws an ApiError
```

Useful options:

| option | default | meaning |
| --- | --- | --- |
| `notifySuccess` | `true` | auto success toast from `message` |
| `notifyError` | `true` | auto error toast on failure |
| `successMessage` | – | override the success text |
| `errorMessage` | – | override the error text |
| `auth` | `false` | send `Authorization: Bearer <access_token>` |
| `redirectOn401` | same as `auth` | expired session → warning + `/login/` |
| `timeout` | `15000` | ms before abort |

Catching an error without a second toast:

```javascript
try {
  await TripwayApi.request(url, { method: "POST", body: payload });
} catch (err) {
  if (!err.notified) showNotification(err.message, "error");
}
```

`err` is a `TripwayApi.ApiError` with `status`, `data`, `notified`, `network`.

## Session helpers

```javascript
TripwayAuth.saveSession(data);      // stores access/refresh/tripway_user
TripwayAuth.currentUser();          // parsed tripway_user or null
TripwayAuth.isAuthenticated();      // token present and not expired
TripwayAuth.requireAuth();          // guard a page; warns + redirects to /login/
TripwayAuth.logout();               // clears storage, toasts, returns to /login/
TripwayAuth.clearSession();
```

## Rules for new pages

1. Include `partials/notifications.html` once.
2. Never call `alert()`, `confirm()`, or `prompt()`.
3. Never write API messages into the DOM — let `TripwayApi.request()` toast them,
   or call `showNotification(...)` yourself.
4. Use `TripwayAuth.requireAuth()` on member-only pages.
5. Redirect only after the toast has been on screen for ~2.5 s.
