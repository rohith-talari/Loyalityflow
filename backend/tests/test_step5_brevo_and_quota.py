"""Step 5 tests: Brevo HTTPS API interface, fail-closed prod validation, preview privacy,
separate marketing consent, per-salon unsubscribe, per-salon daily cap & shared OTP-reserving quota.
"""
import io
import json
import uuid
from unittest.mock import patch

import pytest

import app.config as config_mod
from app.email_provider import BrevoEmailProvider, EmailPayload, get_quota_snapshot
from app.extensions import db
from app.models import Message, SalonUpdate
from app.tasks import dispatch_salon_update, send_otp_email


class _FakeHttpResp:
    def __init__(self, status: int, body: dict):
        self.status = status
        self._bytes = json.dumps(body).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_production_refuses_missing_brevo_key_sender_or_dev_logging():
    base = {
        "ENV": "production",
        "SECRET_KEY": "a" * 40,
        "JWT_SECRET_KEY": "b" * 40,
        "COOKIE_SECURE": True,
        "FRONTEND_ORIGINS": ["https://stamps.example.com"],
        "PUBLIC_CUSTOMER_BASE_URL": "https://stamps.example.com",
        "DEV_LOG_OTP": False,
        "EMAIL_PROVIDER": "brevo",
        "BREVO_API_KEY": "xkeysib-real-key",
        "EMAIL_FROM": "noreply@example.com",
    }
    config_mod.Config.validate_for_runtime(base)

    for bad in [
        {**base, "EMAIL_PROVIDER": "dev"},
        {**base, "DEV_LOG_OTP": True},
        {**base, "BREVO_API_KEY": ""},
        {**base, "EMAIL_FROM": ""},
        {**base, "EMAIL_FROM": "no-reply@loyaltyflow.local"},
        {**base, "EMAIL_PROVIDER": "smtp", "SMTP_HOST": ""},
    ]:
        with pytest.raises(RuntimeError):
            config_mod.Config.validate_for_runtime(bad)


def test_brevo_provider_sends_single_recipient_verified_from_reply_to_and_unsub_header():
    captured = {}

    def _fake_urlopen(req, timeout=20):
        captured["url"] = req.full_url
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeHttpResp(201, {"messageId": "<brevo-msg-123@example.com>"})

    prov = BrevoEmailProvider(api_key="xkeysib-test-123")
    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        res = prov.send(
            EmailPayload(
                to="alice@client.test",
                subject="Festive Offer",
                text="20% off facials",
                from_email="noreply@loyaltyflow.app",
                from_name="Velvet Lounge",
                reply_to="owner@velvet.test",
                unsubscribe_url="https://api.loyaltyflow.app/api/unsubscribe?token=tok1",
            )
        )

    assert res.ok is True and res.provider == "brevo"
    assert res.provider_message_id == "<brevo-msg-123@example.com>"
    assert captured["url"] == "https://api.brevo.com/v3/smtp/email"
    assert captured["headers"]["api-key"] == "xkeysib-test-123"
    assert captured["body"]["sender"] == {"email": "noreply@loyaltyflow.app", "name": "Velvet Lounge"}
    assert captured["body"]["replyTo"] == {"email": "owner@velvet.test"}
    # Strictly ONE recipient per API call (never exposes other recipients)
    assert captured["body"]["to"] == [{"email": "alice@client.test"}]
    assert "List-Unsubscribe" in captured["body"]["headers"]
    assert captured["body"]["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_preview_privacy_per_salon_consent_quota_reserves_otp_and_no_duplicates(
    app, client, make_salon, make_staff, bearer_headers, customer_headers
):
    app.config["EMAIL_PROVIDER"] = "brevo"
    app.config["BREVO_API_KEY"] = "xkeysib-test"
    app.config["EMAIL_FROM"] = "noreply@loyaltyflow.app"
    app.config["EMAIL_DAILY_GLOBAL_LIMIT"] = 5
    app.config["EMAIL_OTP_RESERVED_DAILY"] = 3  # Only 2 marketing emails allowed globally!

    salon_a, _ = make_salon(name="Velvet A")
    salon_a.email = "owner-a@velvet.test"
    salon_a.reply_to_email = "owner-a@velvet.test"
    salon_a.daily_email_limit = 10
    salon_b, _ = make_salon(name="Velvet B")
    salon_b.email = "owner-b@velvet.test"
    db.session.commit()

    make_staff("oa@v.test", salon=salon_a)
    oa_h = bearer_headers("oa@v.test")

    # 3 opted-in clients at Salon A + 1 opted-out client
    customer_headers(salon_a.id, name="C1", email="c1@v.test", marketing_ok=True)
    customer_headers(salon_a.id, name="C2", email="c2@v.test", marketing_ok=True)
    customer_headers(salon_a.id, name="C3", email="c3@v.test", marketing_ok=True)
    customer_headers(salon_a.id, name="NoOpt", email="noopt@v.test", marketing_ok=False)

    # Preview returns aggregate count ONLY (never exposes recipient email addresses!)
    prev = client.post(
        f"/api/salons/{salon_a.id}/updates/preview",
        headers=oa_h,
        json={"title": "Glow Week", "body": "15% off facials", "send_email": True, "send_sms": False},
    )
    assert prev.status_code == 200, prev.get_json()
    pb = prev.get_json()
    assert pb["email_recipients"] == 3
    assert pb["from_email"] == "noreply@loyaltyflow.app"
    assert pb["from_name"] == "Velvet A"
    assert pb["reply_to"] == "owner-a@velvet.test"
    assert pb["global_marketing_remaining"] == 2
    assert pb["otp_reserved_daily"] == 3
    raw_prev = json.dumps(pb)
    assert "c1@v.test" not in raw_prev and "c2@v.test" not in raw_prev and "c3@v.test" not in raw_prev

    # Send update via mocked Brevo HTTP endpoint: ONLY 2 of 3 send (3rd deferred to preserve 3 OTP slots!)
    sent_payloads = []

    def _fake_urlopen(req, timeout=20):
        sent_payloads.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResp(201, {"messageId": f"msg-{len(sent_payloads)}"})

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        upd = client.post(
            f"/api/salons/{salon_a.id}/updates",
            headers=oa_h,
            json={"title": "Glow Week", "body": "15% off facials", "send_email": True, "send_sms": False, "is_public": True},
        )
    assert upd.status_code == 201, upd.get_json()
    body = upd.get_json()
    assert len(sent_payloads) == 2
    assert all(len(p["to"]) == 1 for p in sent_payloads)
    assert all(p["sender"]["email"] == "noreply@loyaltyflow.app" for p in sent_payloads)
    assert body["delivery"]["sent"] == 2
    assert body["delivery"]["deferred"] == 1
    assert body["update"]["status"] == "partial"
    assert body["update"]["sent_count"] == 2
    assert body["update"]["queued_count"] == 1

    # Provider message ID saved on sent rows
    sent_rows = Message.query.filter_by(salon_id=salon_a.id, status="sent").all()
    assert len(sent_rows) == 2 and all(r.provider_message_id for r in sent_rows)

    # Re-dispatching the same update does NOT duplicate sent rows and still respects reserved OTP quota!
    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        again = dispatch_salon_update(uuid.UUID(body["update"]["id"]), salon_id=salon_a.id)
    assert again["queued"] == 0 and again["sent"] == 0 and again["deferred"] == 1
    assert len(sent_payloads) == 2

    # CRITICAL: Transactional OTP login email MUST still succeed using the reserved 3 slots!
    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        assert send_otp_email(to="login@v.test", code="654321", salon_name="Velvet A", purpose="login") is True
    assert len(sent_payloads) == 3
    snap = get_quota_snapshot(app.config)
    assert snap["marketing_sent"] == 2 and snap["transactional_sent"] == 1
    assert snap["marketing_remaining"] == 0 and snap["transactional_remaining"] == 2


def test_per_salon_daily_limit_and_per_salon_unsubscribe_isolation(
    app, client, make_salon, make_staff, bearer_headers, customer_headers
):
    from app.security import generate_unsubscribe_token

    app.config["EMAIL_PROVIDER"] = "brevo"
    app.config["BREVO_API_KEY"] = "xkeysib-test"
    app.config["EMAIL_FROM"] = "noreply@loyaltyflow.app"
    app.config["EMAIL_DAILY_GLOBAL_LIMIT"] = 100
    app.config["EMAIL_OTP_RESERVED_DAILY"] = 20

    salon_a, _ = make_salon(name="Cap A")
    salon_a.daily_email_limit = 1
    salon_b, _ = make_salon(name="Cap B")
    salon_b.daily_email_limit = 10
    db.session.commit()

    make_staff("oa@cap.test", salon=salon_a)
    make_staff("ob@cap.test", salon=salon_b)
    oa_h = bearer_headers("oa@cap.test")
    ob_h = bearer_headers("ob@cap.test")

    _, a1 = customer_headers(salon_a.id, name="Alice", email="alice@shared.test", marketing_ok=True)
    customer_headers(salon_a.id, name="A2", email="a2@cap.test", marketing_ok=True)
    customer_headers(salon_b.id, name="Alice", email="alice@shared.test", marketing_ok=True)

    # Salon A has daily_email_limit=1 -> sends only 1 of 2, defers the other!
    sent = []
    with patch("urllib.request.urlopen", side_effect=lambda req, timeout=20: (sent.append(json.loads(req.data.decode())), _FakeHttpResp(201, {"messageId": f"m-{len(sent)}"}))[1]):
        r_a = client.post(
            f"/api/salons/{salon_a.id}/updates",
            headers=oa_h,
            json={"title": "Offer A", "body": "Only at A", "send_email": True, "send_sms": False},
        )
    assert r_a.status_code == 201
    assert r_a.get_json()["delivery"]["sent"] == 1
    assert r_a.get_json()["delivery"]["deferred"] == 1

    # Alice unsubscribes from Salon A ONLY -> Salon B still emails Alice!
    tok_a = generate_unsubscribe_token(app.config["SECRET_KEY"], a1["id"], str(salon_a.id))
    assert client.post("/api/unsubscribe", json={"token": tok_a}).status_code == 200

    sent.clear()
    with patch("urllib.request.urlopen", side_effect=lambda req, timeout=20: (sent.append(json.loads(req.data.decode())), _FakeHttpResp(201, {"messageId": f"b-{len(sent)}"}))[1]):
        r_b = client.post(
            f"/api/salons/{salon_b.id}/updates",
            headers=ob_h,
            json={"title": "Offer B", "body": "Still OK at B", "send_email": True, "send_sms": False},
        )
    assert r_b.status_code == 201 and r_b.get_json()["delivery"]["sent"] == 1
    assert sent[0]["to"] == [{"email": "alice@shared.test"}]

