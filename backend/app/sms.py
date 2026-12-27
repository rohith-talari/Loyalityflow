"""Pluggable SMS delivery adapter (Twilio REST API, generic webhook, or local dev logging)."""
import base64
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from flask import current_app

_sms_error_local = threading.local()


def _redact_sms_error(text: str | None) -> str:
    if not text:
        return "SMS provider rejected the request"
    cleaned = re.sub(r"(?i)(bearer|basic)\s+[A-Za-z0-9\-_\.=+/]+", r"\1 [REDACTED]", str(text))
    cleaned = re.sub(r"AC[0-9a-fA-F]{32}", "[REDACTED_SID]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:180]


def get_last_sms_error() -> tuple[str | None, str | None]:
    """Return (code, redacted_message) for the most recent deliver_sms failure on this thread."""
    return getattr(_sms_error_local, "last", (None, None))


def sms_provider_status(cfg=None) -> dict:
    """Return active SMS transport info without exposing secrets."""
    c = cfg if cfg is not None else current_app.config
    if c.get("TWILIO_ACCOUNT_SID") and c.get("TWILIO_AUTH_TOKEN") and c.get("TWILIO_FROM_NUMBER"):
        return {"configured": True, "provider": "twilio"}
    if c.get("SMS_WEBHOOK_URL"):
        return {"configured": True, "provider": "webhook"}
    if c.get("ENV") == "development" and c.get("DEV_LOG_SMS"):
        return {"configured": True, "provider": "dev_log"}
    return {"configured": False, "provider": "none"}


def normalize_phone(phone: str | None, *, default_country_code: str = "+91") -> str | None:
    if not phone:
        return None
    raw = str(phone).strip()
    if not raw:
        return None
    has_plus = raw.startswith("+")
    cleaned = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
        has_plus = True
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15:
        return None
    if has_plus:
        return f"+{digits}"
    # Local 10-digit Indian mobile numbers (starting 6-9) should not become +98/+86 etc.
    if len(digits) == 10 and digits[0] in "6789" and default_country_code:
        cc = default_country_code if default_country_code.startswith("+") else f"+{default_country_code}"
        return f"{cc}{digits}"
    return f"+{digits}"


def deliver_sms(
    *,
    to: str,
    text: str,
    salon_name: str | None = None,
    salon_code: str | None = None,
    include_opt_out: bool = True,
) -> bool:
    """Deliver a marketing/reminder or transactional OTP SMS via Twilio, webhook, or dev log."""
    _sms_error_local.last = (None, None)
    cfg = current_app.config
    default_cc = str(cfg.get("DEFAULT_SMS_COUNTRY_CODE") or "+91")
    phone = normalize_phone(to, default_country_code=default_cc)
    if not phone:
        _sms_error_local.last = ("invalid_phone", "Phone number is invalid.")
        return False

    body = text.strip()
    if include_opt_out and "STOP" not in body.upper():
        body = f"{body} Reply STOP to opt out."
    label = f"{salon_name} ({salon_code})" if (salon_name and salon_code) else (salon_name or salon_code or "")
    if label and not body.startswith(label):
        body = f"{label}: {body}"
    body = body[:320]

    sid = str(cfg.get("TWILIO_ACCOUNT_SID") or "").strip()
    token = str(cfg.get("TWILIO_AUTH_TOKEN") or "").strip()
    from_num = str(cfg.get("TWILIO_FROM_NUMBER") or "").strip()
    if sid and token and from_num:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{urllib.parse.quote(sid)}/Messages.json"
        payload = urllib.parse.urlencode({"To": phone, "From": from_num, "Body": body}).encode("utf-8")
        auth = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Basic {auth}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    _sms_error_local.last = ("sms_send_failed", f"Twilio returned HTTP {resp.status}")
                return ok
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"Twilio HTTP {exc.code}: {detail}"))
            return False
        except (urllib.error.URLError, OSError) as exc:
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"Twilio network error: {exc}"))
            return False

    webhook_url = str(cfg.get("SMS_WEBHOOK_URL") or "").strip()
    if webhook_url:
        headers = {"Content-Type": "application/json"}
        wh_token = str(cfg.get("SMS_WEBHOOK_TOKEN") or "").strip()
        if wh_token:
            headers["Authorization"] = f"Bearer {wh_token}"
        payload = json.dumps(
            {
                "to": phone,
                "message": body,
                "sender": salon_name or "LoyaltyFlow",
                "salon_code": salon_code or "",
            }
        ).encode("utf-8")
        req = urllib.request.Request(webhook_url, data=payload, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    _sms_error_local.last = ("sms_send_failed", f"SMS webhook returned HTTP {resp.status}")
                return ok
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"SMS webhook HTTP {exc.code}: {detail}"))
            return False
        except (urllib.error.URLError, OSError) as exc:
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"SMS webhook error: {exc}"))
            return False

    if cfg.get("ENV") == "development" and cfg.get("DEV_LOG_SMS"):
        print(f"[DEV SMS] to={phone} body={body}", flush=True)
        return True

    _sms_error_local.last = (
        "sms_unconfigured",
        "SMS is not configured on this server (set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER or SMS_WEBHOOK_URL).",
    )
    return False
