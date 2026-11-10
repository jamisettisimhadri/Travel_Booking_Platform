"""
SMS delivery helpers for OTP codes.

Delivery is controlled by ``SMS_BACKEND`` in settings (or the matching
environment variable):

* ``console`` (default) - prints the message to the server console. No account
  required; use this for development.
* ``twilio``  - sends a real SMS through Twilio. Requires
  ``TWILIO_ACCOUNT_SID``, ``TWILIO_AUTH_TOKEN`` and ``TWILIO_FROM_NUMBER``
  (or ``TWILIO_WHATSAPP_FROM`` for the WhatsApp sandbox).
* ``twilio_verify`` - lets Twilio Verify generate, send and validate the code.
  Requires ``TWILIO_ACCOUNT_SID``, ``TWILIO_AUTH_TOKEN`` and
  ``TWILIO_VERIFY_SERVICE_SID``. No phone number purchase is needed and Twilio
  uses its own approved senders, so this works for India without DLT setup.
* ``webhook`` - POSTs ``{"to": ..., "message": ...}`` as JSON to
  ``SMS_WEBHOOK_URL``. Use this for any other gateway (MSG91, Fast2SMS,
  Textlocal, your own service, ...). An optional ``SMS_WEBHOOK_TOKEN`` is sent
  as a Bearer token.

Only the Python standard library is used, so no extra package is required.
"""

import base64
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)


class SMSDeliveryError(Exception):
    """Raised when an SMS could not be delivered."""


def normalize_phone_number(value):
    """Keep digits and a leading ``+`` so stored numbers match user input."""
    value = (value or "").strip()
    digits = "".join(ch for ch in value if ch.isdigit())
    if not digits:
        return ""
    return ("+" if value.startswith("+") else "") + digits


def to_e164(phone_number):
    """Convert a phone number to E.164 (``+<country><number>``) when possible."""
    value = (phone_number or "").strip()
    digits = "".join(ch for ch in value if ch.isdigit())

    if not digits:
        return ""

    if value.startswith("+"):
        return f"+{digits}"

    country_code = str(getattr(settings, "SMS_DEFAULT_COUNTRY_CODE", "") or "").lstrip("+")
    if country_code and not digits.startswith(country_code):
        digits = country_code + digits

    return f"+{digits}"


def current_backend():
    return (getattr(settings, "SMS_BACKEND", "console") or "console").lower()


def effective_backend():
    """The backend that will actually be used.

    If ``SMS_BACKEND=twilio`` is set but no sender number is configured, fall
    back to Twilio Verify (which needs no number) so OTP delivery still works.
    """
    backend = current_backend()
    if backend == "twilio":
        sender = (
            getattr(settings, "TWILIO_FROM_NUMBER", "")
            or getattr(settings, "TWILIO_WHATSAPP_FROM", "")
        )
        if not sender and getattr(settings, "TWILIO_VERIFY_SERVICE_SID", ""):
            logger.warning(
                "SMS_BACKEND=twilio has no sender number; using Twilio Verify instead."
            )
            return "twilio_verify"
    return backend


def send_sms(phone_number, message):
    """Send a free-form ``message`` to ``phone_number``.

    Returns the delivery channel name. Raises :class:`SMSDeliveryError` when the
    configured gateway rejects the message.
    """
    backend = effective_backend()

    if backend == "twilio":
        return _send_twilio(phone_number, message)
    if backend == "webhook":
        return _send_webhook(phone_number, message)

    # Development fallback: nothing leaves the machine.
    print(f"[SMS] to {phone_number}: {message}")
    logger.warning("SMS to %s: %s", phone_number, message)
    return "console"


def send_otp_sms(phone_number, code):
    """Send an OTP ``code`` to ``phone_number``.

    With the ``twilio_verify`` backend Twilio creates and stores the code
    itself, so the supplied ``code`` is ignored (Twilio cannot send a custom
    code without enabling ``custom_code_enabled`` on the Verify service).
    """
    if effective_backend() == "twilio_verify":
        return send_verification(phone_number)

    message = (
        f"Your Tripway verification code is {code}. "
        "It expires in 5 minutes. Do not share this code."
    )
    return send_sms(phone_number, message)


def send_verification(phone_number, channel="sms"):
    """Ask Twilio Verify to generate and send a code. Returns the channel name."""
    sid, token, service_sid = _twilio_verify_config()

    destination = to_e164(phone_number)
    if not destination:
        raise SMSDeliveryError(f"Cannot determine a valid E.164 number for {phone_number!r}.")

    url = f"https://verify.twilio.com/v2/Services/{service_sid}/Verifications"
    _twilio_post(url, sid, token, {"To": destination, "Channel": channel})
    return "twilio_verify"


def check_verification(phone_number, code):
    """Return True when Twilio Verify accepts ``code`` for ``phone_number``."""
    sid, token, service_sid = _twilio_verify_config()

    destination = to_e164(phone_number)
    if not destination:
        return False

    url = f"https://verify.twilio.com/v2/Services/{service_sid}/VerificationCheck"
    data = _twilio_post(url, sid, token, {"To": destination, "Code": code})
    return str(data.get("status", "")).lower() == "approved"


def _twilio_verify_config():
    sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
    token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
    service_sid = getattr(settings, "TWILIO_VERIFY_SERVICE_SID", "")

    if not (sid and token and service_sid):
        raise SMSDeliveryError(
            "Twilio Verify is not configured. Set TWILIO_ACCOUNT_SID, "
            "TWILIO_AUTH_TOKEN and TWILIO_VERIFY_SERVICE_SID."
        )
    return sid, token, service_sid


def _send_twilio(phone_number, message):
    sid = getattr(settings, "TWILIO_ACCOUNT_SID", "")
    token = getattr(settings, "TWILIO_AUTH_TOKEN", "")
    sender = (
        getattr(settings, "TWILIO_FROM_NUMBER", "")
        or getattr(settings, "TWILIO_WHATSAPP_FROM", "")
    )

    if not (sid and token and sender):
        raise SMSDeliveryError(
            "Twilio is not configured. Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN "
            "and TWILIO_FROM_NUMBER (or TWILIO_WHATSAPP_FROM)."
        )

    destination = to_e164(phone_number)
    if not destination:
        raise SMSDeliveryError(f"Cannot determine a valid E.164 number for {phone_number!r}.")

    if sender.startswith("whatsapp:"):
        if not destination.startswith("whatsapp:"):
            destination = f"whatsapp:{destination}"
        channel = "twilio-whatsapp"
    else:
        channel = "twilio"

    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    _twilio_post(url, sid, token, {"To": destination, "From": sender, "Body": message})
    return channel


def _send_webhook(phone_number, message):
    url = getattr(settings, "SMS_WEBHOOK_URL", "")
    if not url:
        raise SMSDeliveryError("SMS_WEBHOOK_URL is not configured.")

    data = json.dumps({"to": phone_number, "message": message}).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Content-Type", "application/json")

    token = getattr(settings, "SMS_WEBHOOK_TOKEN", "")
    if token:
        request.add_header("Authorization", f"Bearer {token}")

    _perform_request(request)
    return "webhook"


def _twilio_post(url, sid, token, params):
    data = urllib.parse.urlencode(params).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    credentials = base64.b64encode(f"{sid}:{token}".encode()).decode()
    request.add_header("Authorization", f"Basic {credentials}")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")

    body = _perform_request(request)
    try:
        return json.loads(body) if body else {}
    except ValueError:
        return {}


def _perform_request(request):
    """Perform ``request`` and return the response body as text."""
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                raise SMSDeliveryError(f"SMS gateway returned HTTP {response.status}")
            return response.read().decode(errors="ignore")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="ignore")
        raise SMSDeliveryError(_describe_gateway_error(exc.code, body)) from exc
    except urllib.error.URLError as exc:
        raise SMSDeliveryError(f"Could not reach SMS gateway: {exc.reason}") from exc


def _describe_gateway_error(status, body):
    try:
        payload = json.loads(body)
    except ValueError:
        payload = {}

    code = payload.get("code")
    message = payload.get("message")
    if message:
        if code:
            return f"SMS gateway error {code}: {message}"
        return f"SMS gateway error: {message}"
    return f"SMS gateway error: HTTP {status} {body}".strip()
