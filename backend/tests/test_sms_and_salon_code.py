"""Tests for SMS fixes (Brevo SMS, Indian phone normalization + error reporting), salon codes, and reply-to OTP/update emails."""
import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

from app.email_provider import EmailSendResult
from app.models import Message
from app.security import format_salon_code
from app.sms import deliver_sms, format_sms_body, get_last_sms_error, normalize_phone, sms_provider_status
from app.tasks import send_otp_email


def test_format_salon_code_deterministic_and_normalize_indian_phone():
    sid = "cf12a4a5-2c3c-478d-a63d-4b42cf9abb35"
    code = format_salon_code(sid)
    assert code == format_salon_code(sid)
    assert code.startswith("SLN-") and len(code) == 10 and code[4:].isdigit()

    assert normalize_phone("9876543210") == "+919876543210"
    assert normalize_phone("+91 98765 43210") == "+919876543210"
    assert normalize_phone("0014155551234") == "+14155551234"
    assert normalize_phone("123") is None

    long_sms = format_sms_body(
        text="A" * 400,
        salon_name="Royal Cuts",
        salon_code="SLN-123456",
        include_opt_out=True,
    )
    assert len(long_sms) <= 320
    assert long_sms.startswith("Royal Cuts (SLN-123456): ")
    assert long_sms.endswith("Reply STOP to opt out.")


def test_sms_unconfigured_reports_honest_error(app):
    with app.app_context():
        app.config["SMS_PROVIDER"] = ""
        app.config["BREVO_SMS_ENABLED"] = False
        app.config["TWILIO_ACCOUNT_SID"] = ""
        app.config["SMS_WEBHOOK_URL"] = ""
        app.config["DEV_LOG_SMS"] = False
        ok = deliver_sms(to="9876543210", text="Hi!", salon_name="Trend", salon_code="SLN-123456")
        assert ok is False
        code, detail = get_last_sms_error()
        assert code == "sms_unconfigured"
        assert "not connected" in (detail or "").lower() or "aren't connected" in (detail or "").lower()


def test_brevo_sms_provider_status_payload_and_redaction(app):
    with app.app_context():
        app.config["SMS_PROVIDER"] = ""
        app.config["TWILIO_ACCOUNT_SID"] = ""
        app.config["SMS_WEBHOOK_URL"] = ""
        app.config["DEV_LOG_SMS"] = False
        app.config["BREVO_API_KEY"] = "xkeysib-secret1234567890-abcdef"
        app.config["BREVO_SMS_ENABLED"] = False
        app.config["BREVO_SMS_SENDER"] = "Loyalty Flow Salon!"

        # Off by default so email-only Brevo accounts aren't unexpectedly billed or errored.
        assert sms_provider_status() == {"configured": False, "provider": "none"}

        # Explicitly enabled reuses BREVO_API_KEY.
        app.config["BREVO_SMS_ENABLED"] = True
        assert sms_provider_status() == {"configured": True, "provider": "brevo"}

        captured = {}

        def fake_urlopen(req, timeout=15):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            resp = MagicMock()
            resp.status = 201
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            return resp

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok = deliver_sms(
                to="9876543210",
                text="Your verification code is 654321.",
                salon_name="Trend Salon",
                salon_code="SLN-123456",
                include_opt_out=False,
                sms_type="transactional",
            )
        assert ok is True
        assert captured["url"] == "https://api.brevo.com/v3/transactionalSMS/send"
        assert captured["headers"]["api-key"] == "xkeysib-secret1234567890-abcdef"
        assert captured["body"]["recipient"] == "919876543210"
        assert captured["body"]["sender"] == "LoyaltyFlow"
        assert len(captured["body"]["sender"]) <= 11
        assert captured["body"]["type"] == "transactional"
        assert captured["body"]["unicodeEnabled"] is False
        assert "SLN-123456" in captured["body"]["content"]
        assert "STOP" not in captured["body"]["content"]

        # Marketing update with non-ASCII character (₹) flips unicodeEnabled=True and type="marketing".
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok_mkt = deliver_sms(
                to="+919876543210",
                text="Flat ₹200 off haircuts!",
                salon_name="Trend Salon",
                salon_code="SLN-123456",
                include_opt_out=True,
            )
        assert ok_mkt is True
        assert captured["body"]["type"] == "marketing"
        assert captured["body"]["unicodeEnabled"] is True
        assert "STOP" in captured["body"]["content"]

        # HTTP error must redact xkeysib-... key material.
        err = urllib.error.HTTPError(
            url="https://api.brevo.com/v3/transactionalSMS/send",
            code=403,
            msg="Forbidden",
            hdrs={},
            fp=io.BytesIO(b'{"message":"SMS disabled for key xkeysib-secret1234567890-abcdef"}'),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            ok_fail = deliver_sms(to="9876543210", text="Hi", include_opt_out=False, sms_type="transactional")
        assert ok_fail is False
        code, detail = get_last_sms_error()
        assert code == "sms_send_failed"
        assert "xkeysib-secret" not in (detail or "")
        assert "[REDACTED_BREVO_KEY]" in (detail or "")
        assert "Brevo SMS HTTP 403" in (detail or "")


def test_otp_email_includes_salon_reply_to_and_salon_code(app):
    captured = []

    class CapturingProvider:
        name = "brevo"

        def send(self, payload):
            captured.append(payload)
            return EmailSendResult(ok=True, provider="brevo", provider_message_id="m1")

    with (
        app.app_context(),
        patch("app.tasks.get_email_provider", return_value=CapturingProvider()),
        patch("app.tasks.reserve_email_quota", return_value=(True, None)),
    ):
        ok = send_otp_email(
            to="client@example.com",
            code="123456",
            salon_name="Trend Salon",
            purpose="login",
            reply_to="owner@trendsalon.com",
            salon_code="SLN-554433",
        )
    assert ok is True
    p = captured[0]
    assert p.from_name == "Trend Salon"
    assert p.reply_to == "owner@trendsalon.com"
    assert "SLN-554433" in p.subject
    assert "SLN-554433" in p.text
    assert "owner@trendsalon.com" in p.text


def test_salon_updates_share_to_email_and_sms_with_salon_code_and_reply_to(
    app, make_salon, make_staff, bearer_headers, customer_headers
):
    salon, _ = make_salon(name="Royal Cuts")
    make_staff("royal@cuts.test", role="owner", salon=salon)
    h = bearer_headers("royal@cuts.test")
    expected_code = format_salon_code(salon.id)

    # Customer opted into BOTH email and SMS with local 10-digit Indian phone.
    customer_headers(
        salon.id,
        name="Ananya",
        email="ananya@cuts.test",
        phone="9876543210",
        marketing_ok=True,
        sms_ok=True,
    )

    c = app.test_client()
    pub = c.get(f"/api/salons/{salon.id}/public").get_json()
    assert pub["salon_code"] == expected_code

    qr = c.get("/api/owner/display-qr", headers=h).get_json()
    assert qr["salon_code"] == expected_code

    prev = c.post(
        f"/api/salons/{salon.id}/updates/preview",
        headers=h,
        json={"title": "Festive Offer", "body": "20% off all cuts", "send_email": True, "send_sms": True},
    ).get_json()
    assert prev["salon_code"] == expected_code
    assert prev["email_recipients"] == 1
    assert prev["sms_recipients"] == 1
    assert "sms_provider" in prev
    assert expected_code in prev["body_preview"]
    assert prev["sms_preview"] and "Royal Cuts" in prev["sms_preview"]
    assert expected_code in prev["sms_preview"]
    assert "STOP" in prev["sms_preview"]

    # Post update with unconfigured SMS -> marks SMS failed immediately with clear last_error.
    with patch("app.tasks.deliver_email", return_value=EmailSendResult(ok=True, provider="brevo", provider_message_id="e1")):
        sent = c.post(
            f"/api/salons/{salon.id}/updates",
            headers=h,
            json={"title": "Festive Offer", "body": "20% off all cuts", "send_email": True, "send_sms": True},
        )
    assert sent.status_code == 201, sent.get_json()
    body = sent.get_json()
    assert body["delivery"]["sent"] == 1
    assert body["delivery"]["failed"] == 1
    with app.app_context():
        sms_msg = Message.query.filter_by(salon_id=salon.id, channel="sms").one()
        email_msg = Message.query.filter_by(salon_id=salon.id, channel="email").one()
        assert sms_msg.status == "failed"
        assert "not connected" in (sms_msg.last_error or "").lower() or "aren't connected" in (sms_msg.last_error or "").lower()
        assert email_msg.subject == "Royal Cuts: Festive Offer"
        assert expected_code in email_msg.text
