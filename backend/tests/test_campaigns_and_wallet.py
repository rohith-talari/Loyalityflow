"""Tests for birthday/win-back campaigns, STOP opt-out suppression, and modular wallet adapters."""
import json
from datetime import date, datetime, timedelta, timezone
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from app.extensions import db
from app.models import AuditLog, ConsentRecord, CustomerProfile, Message, Visit
from app.qr_service import ensure_daily_qr
from app.security import compute_webhook_signature, generate_unsubscribe_token, token_hash
from app.tasks import send_campaigns


def test_birthday_and_winback_campaigns_and_opt_out_suppression(app, client, make_salon, join_customer):
    from app.models import CustomerInboxItem, PushSubscription
    from app.web_push import WebPushResult

    salon, _ = make_salon(timezone="UTC", winback_days=45)
    now = datetime(2026, 2, 28, 12, 0, tzinfo=timezone.utc)  # non-leap year -> Feb 29 maps to Feb 28!

    join_customer(
        salon.id,
        name="Asha",
        email="asha@example.com",
        phone="+919999900001",
        birthday="1996-02-29",
        marketing_ok=True,
    )
    a_prof = CustomerProfile.query.filter_by(email="asha@example.com").one()
    a_prof.push_ok = True
    db.session.add(
        PushSubscription(
            salon_id=salon.id,
            customer_id=a_prof.customer_id,
            endpoint="https://fcm.googleapis.com/fcm/send/asha-1",
            endpoint_hash="1" * 64,
            p256dh="p1",
            auth="a1",
            is_active=True,
        )
    )
    qr, _ = ensure_daily_qr(salon, now_utc=now)
    db.session.add(
        Visit(
            salon_id=salon.id,
            customer_id=a_prof.customer_id,
            daily_qr_id=qr.id,
            source="qr_scan",
            status="stamped",
            distance_meters=12.0,
            stamped_at=now - timedelta(days=46),
        )
    )

    join_customer(
        salon.id,
        name="Bharat",
        email="bharat@example.com",
        phone="+919999900002",
        birthday="1990-02-28",
        marketing_ok=True,
    )
    b_prof = CustomerProfile.query.filter_by(email="bharat@example.com").one()
    b_prof.push_ok = True
    db.session.add(
        PushSubscription(
            salon_id=salon.id,
            customer_id=b_prof.customer_id,
            endpoint="https://fcm.googleapis.com/fcm/send/bharat-1",
            endpoint_hash="2" * 64,
            p256dh="p2",
            auth="a2",
            is_active=True,
        )
    )
    db.session.commit()

    # Phase 1: route birthday & winback into Updates Inbox + Web Push queue (ZERO emails!)
    q_stats = send_campaigns(
        now_utc=now,
        push_sender=lambda **kw: WebPushResult(ok=False, error="temporary failure"),
    )
    assert Message.query.filter_by(channel="email").count() == 0
    assert CustomerInboxItem.query.filter_by(salon_id=salon.id).count() == 3
    assert q_stats["queued"] == 3  # Asha birthday + Asha winback + Bharat birthday
    assert Message.query.filter_by(channel="push", status="queued").count() == 3

    # Phase 2: Invalid webhook signature rejected (401)
    bad_body = json.dumps({"phone": "+919999900002", "body": "STOP"}).encode("utf-8")
    assert client.post("/api/webhooks/opt-out", data=bad_body, content_type="application/json", headers={"X-LoyaltyFlow-Signature": "sha256=bad"}).status_code == 401

    # Valid HMAC-signed STOP webhook opts Bharat out (including push!) & suppresses his queued push
    sig = compute_webhook_signature(app.config["OPT_OUT_WEBHOOK_SECRET"], bad_body)
    ok_hook = client.post(
        "/api/webhooks/opt-out",
        data=bad_body,
        content_type="application/json",
        headers={"X-LoyaltyFlow-Signature": f"sha256={sig}"},
    )
    assert ok_hook.status_code == 200
    assert ok_hook.get_json()["suppressed_messages"] == 1

    sent_push = []
    s_stats = send_campaigns(
        now_utc=now,
        push_sender=lambda **kw: (sent_push.append(kw["endpoint"]), WebPushResult(ok=True, status_code=201))[1],
    )
    assert s_stats["push_accepted"] == 2
    assert all("asha-1" in ep for ep in sent_push)
    assert all("bharat-1" not in ep for ep in sent_push)

    # Signed unsubscribe link opts Asha out too
    unsub_tok = generate_unsubscribe_token(app.config["SECRET_KEY"], str(a_prof.customer_id), str(salon.id))
    unsub_res = client.post("/api/unsubscribe", json={"token": unsub_tok})
    assert unsub_res.status_code == 200
    db.session.refresh(a_prof)
    assert a_prof.marketing_ok is False and a_prof.push_ok is False and a_prof.opted_out_at is not None
    assert ConsentRecord.query.filter_by(customer_id=a_prof.customer_id, action="opt_out").count() == 1


def test_wallet_adapters_isolated_behind_feature_flag(app, client, make_salon, join_customer):
    salon, _ = make_salon()
    member = join_customer(salon.id)

    # Default: feature flag OFF -> opaque token only, no wallet URLs, Apple pass endpoint returns 404
    card_off = client.post("/api/card", json={"token": member["token"]}).get_json()
    assert card_off["wallet"]["enabled"] is False
    assert card_off["wallet"]["default_credential"] == "opaque_member_token"
    assert card_off["google_wallet_url"] is None
    assert card_off["apple_wallet_url"] is None
    assert client.post("/api/card/apple-pass", json={"token": member["token"]}).status_code == 404

    # Enable Google Wallet with ephemeral RSA test keypair
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_key_bytes if hasattr(priv, "private_key_bytes") else priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    app.config["WALLET_PASSES_ENABLED"] = True
    app.config["GOOGLE_WALLET_ENABLED"] = True
    app.config["GOOGLE_WALLET_ISSUER_ID"] = "3388000000012345678"
    app.config["GOOGLE_WALLET_KEY_JSON"] = json.dumps(
        {"client_email": "wallet@test.iam.gserviceaccount.com", "private_key": pem.decode("utf-8")}
    )

    card_on = client.post("/api/card", json={"token": member["token"]}).get_json()
    assert card_on["wallet"]["enabled"] is True
    assert card_on["google_wallet_url"].startswith("https://pay.google.com/gp/v/save/")
    assert card_on["apple_wallet_url"] is None
