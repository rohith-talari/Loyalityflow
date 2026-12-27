"""Pluggable SMS delivery adapter (Twilio REST API, generic webhook, or local dev logging)."""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from flask import current_app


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


def normalize_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    raw = str(phone).strip()
    if not raw:
        return None
    cleaned = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15:
        return None
    return cleaned if cleaned.startswith("+") else f"+{digits}"


def deliver_sms(*, to: str, text: str, salon_name: str | None = None, include_opt_out: bool = True) -> bool:
    """Deliver a marketing/reminder or transactional OTP SMS via Twilio, webhook, or dev log."""
    phone = normalize_phone(to)
    if not phone:
        return False

    cfg = current_app.config
    body = text.strip()
    if include_opt_out and "STOP" not in body.upper():
        body = f"{body} Reply STOP to opt out."
    if salon_name and not body.startswith(salon_name):
        body = f"{salon_name}: {body}"
    body = body[:320]

    sid = cfg.get("TWILIO_ACCOUNT_SID") or ""
    token = cfg.get("TWILIO_AUTH_TOKEN") or ""
    from_num = cfg.get("TWILIO_FROM_NUMBER") or ""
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
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300

    webhook_url = cfg.get("SMS_WEBHOOK_URL") or ""
    if webhook_url:
        headers = {"Content-Type": "application/json"}
        wh_token = cfg.get("SMS_WEBHOOK_TOKEN") or ""
        if wh_token:
            headers["Authorization"] = f"Bearer {wh_token}"
        payload = json.dumps({"to": phone, "message": body, "sender": salon_name or "LoyaltyFlow"}).encode("utf-8")
        req = urllib.request.Request(webhook_url, data=payload, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300

    if cfg.get("ENV") == "development" and cfg.get("DEV_LOG_SMS"):
        print(f"[DEV SMS] to={phone} body={body}", flush=True)
        return True

    return False
