"""Phase 3 tests: Brevo codes-only email restriction, RFC 8291/8292 Web Push, Updates Inbox, and dead-sub cleanup."""
from __future__ import annotations

import base64
import json
import os
import struct
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.extensions import db
from app.models import (
    ConsentRecord,
    Customer,
    CustomerInboxItem,
    CustomerProfile,
    DailyQr,
    Message,
    PushSubscription,
    SalonPushUsage,
    SalonService,
    SalonUpdate,
    Visit,
)
from app.tasks import (
    _flush_queued_messages,
    deliver_email,
    dispatch_salon_update,
    send_campaigns,
    send_otp_email,
)
from app.web_push import (
    WebPushResult,
    build_vapid_auth_header,
    encrypt_web_push_payload,
    generate_vapid_keypair,
    validate_push_endpoint,
)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * ((4 - len(s) % 4) % 4))


def _make_browser_sub():
    ua_priv = ec.generate_private_key(ec.SECP256R1())
    ua_pub = ua_priv.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    auth_secret = os.urandom(16)
    return ua_priv, _b64u(ua_pub), _b64u(auth_secret)


def test_rfc8291_encryption_roundtrip_and_vapid_es256_signature():
    # 1. Generate browser subscription keypair & encrypt
    ua_priv, p256dh_b64, auth_b64 = _make_browser_sub()
    payload = json.dumps({"title": "Glow Studio", "body": "Weekend offer!", "url": "/updates"}).encode("utf-8")
    blob = encrypt_web_push_payload(payload, p256dh_b64, auth_b64)

    # 2. Decrypt as the browser push agent (RFC 8291 + RFC 8188)
    salt = blob[:16]
    rs, idlen = struct.unpack("!IB", blob[16:21])
    assert rs == 4096 and idlen == 65
    as_pub_bytes = blob[21 : 21 + idlen]
    ciphertext = blob[21 + idlen :]
    as_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
    ua_pub_bytes = _b64u_dec(p256dh_b64)
    auth_secret = _b64u_dec(auth_b64)
    ecdh = ua_priv.exchange(ec.ECDH(), as_pub)
    ikm = HKDF(hashes.SHA256(), 32, auth_secret, b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes).derive(ecdh)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    plain_padded = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert plain_padded.endswith(b"\x02")
    assert plain_padded[:-1] == payload

    # 3. Verify VAPID ES256 header signature
    vapid_pub, vapid_priv = generate_vapid_keypair()
    header = build_vapid_auth_header(
        endpoint="https://fcm.googleapis.com/fcm/send/test-token",
        subject="mailto:alerts@example.com",
        public_key_b64=vapid_pub,
        private_key_b64=vapid_priv,
        now_ts=1760000000,
    )
    assert header.startswith("vapid t=")
    jwt_part = header.split("t=")[1].split(",")[0]
    h_b64, p_b64, s_b64 = jwt_part.split(".")
    claims = json.loads(_b64u_dec(p_b64))
    assert claims["aud"] == "https://fcm.googleapis.com"
    assert claims["sub"] == "mailto:alerts@example.com"
    raw_sig = _b64u_dec(s_b64)
    der_sig = encode_dss_signature(int.from_bytes(raw_sig[:32], "big"), int.from_bytes(raw_sig[32:], "big"))
    pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _b64u_dec(vapid_pub))
    pub_key.verify(der_sig, f"{h_b64}.{p_b64}".encode("ascii"), ec.ECDSA(hashes.SHA256()))

    # 4. SSRF endpoint validation
    assert validate_push_endpoint("http://example.com/push")[0] is False
    assert validate_push_endpoint("https://localhost/push")[0] is False
    assert validate_push_endpoint("https://127.0.0.1/push")[0] is False
    assert validate_push_endpoint("https://169.254.169.254/latest/meta-data")[0] is False
    assert validate_push_endpoint("https://192.168.1.5/push")[0] is False
    assert validate_push_endpoint("https://10.0.0.1/push")[0] is False
    assert validate_push_endpoint("https://fcm.googleapis.com/fcm/send/abc", allow_http_local=True)[0] is True


def test_email_is_codes_only_and_legacy_queued_email_is_suppressed(app, client, make_salon, make_staff, join_customer, bearer_headers):
    salon, _ = make_salon(name="Luma Hair")
    make_staff("owner@luma.test", salon=salon)
    hdr = bearer_headers("owner@luma.test")
    cust = join_customer(salon.id, name="Asha", email="asha@example.com", marketing_ok=True)

    # 1. deliver_email refuses non-code sends
    res = deliver_email(to="asha@example.com", subject="Promo", text="20% off")
    assert res.ok is False and res.provider == "disabled"

    # 2. send_otp_email works for one-time codes
    assert send_otp_email(to="asha@example.com", code="123456", salon_name="Luma Hair", purpose="login") is True

    # 3. Legacy queued email row is suppressed as email_codes_only (never sent!)
    db.session.add(
        Message(
            salon_id=salon.id,
            customer_id=db.session.get(Customer, __import__("uuid").UUID(cust["customer_id"])).id,
            kind="salon_update",
            channel="email",
            key="legacy-email-1",
            subject="Old promo",
            text="Should never email",
            status="queued",
        )
    )
    db.session.commit()
    flushed = _flush_queued_messages(ref_now=datetime.now(timezone.utc), only_salon_id=salon.id)
    assert flushed["sent"] == 0 and flushed["suppressed"] == 1
    msg = Message.query.filter_by(key="legacy-email-1").one()
    assert msg.status == "suppressed" and msg.suppression_reason == "email_codes_only"

    # 4. Owner posting an update with send_email=True is forced to send_email=False
    r = client.post(
        f"/api/salons/{salon.id}/updates",
        headers=hdr,
        json={"title": "Sunday special", "body": "Drop in for styling.", "send_email": True, "send_push": False},
    )
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body["email_codes_only"] is True
    assert body["update"]["send_email"] is False
    assert Message.query.filter_by(salon_id=salon.id, channel="email", status="queued").count() == 0
    assert Message.query.filter_by(salon_id=salon.id, channel="email", status="sent").count() == 0


def test_push_opt_in_inbox_dedup_dead_sub_cleanup_quota_and_two_salon_isolation(
    app, client, make_salon, make_staff, customer_headers, bearer_headers
):
    pub, priv = generate_vapid_keypair()
    app.config["VAPID_PUBLIC_KEY"] = pub
    app.config["VAPID_PRIVATE_KEY"] = priv
    app.config["VAPID_SUBJECT"] = "mailto:ops@loyaltyflow.test"

    salon_a, _ = make_salon(name="Salon Alpha")
    salon_b, _ = make_salon(name="Salon Beta")
    make_staff("alpha@test.com", salon=salon_a)
    make_staff("beta@test.com", salon=salon_b)
    hdr_a = bearer_headers("alpha@test.com")
    hdr_b = bearer_headers("beta@test.com")

    # Owner cannot edit monthly_push_limit directly (host-only quota)
    r_quota_deny = client.patch(
        f"/api/salons/{salon_a.id}/settings",
        headers=hdr_a,
        json={"monthly_push_limit": 9999},
    )
    assert r_quota_deny.status_code == 403

    cust_a_hdr, cust_a = customer_headers(salon_a.id, name="Meera", email="meera@example.com")
    cust_a2_hdr, cust_a2 = customer_headers(salon_a.id, name="NoPush", email="nopush@example.com")
    cust_b_hdr, cust_b = customer_headers(salon_b.id, name="Rohan", email="rohan@example.com")

    # VAPID key endpoint never leaks private key
    kv = client.get("/api/customer/push/vapid-key").get_json()
    assert kv["configured"] is True and kv["public_key"] == pub and priv not in json.dumps(kv)

    # Meera subscribes two devices to Salon Alpha (second will return 410 Gone)
    _, p1, a1 = _make_browser_sub()
    _, p2, a2 = _make_browser_sub()
    ep_live = "https://fcm.googleapis.com/fcm/send/live-device-1"
    ep_dead = "https://fcm.googleapis.com/fcm/send/dead-device-2"

    assert client.post(
        "/api/customer/push/subscribe",
        headers=cust_a_hdr,
        json={"subscription": {"endpoint": ep_live, "keys": {"p256dh": p1, "auth": a1}}},
    ).status_code == 200
    assert client.post(
        "/api/customer/push/subscribe",
        headers=cust_a_hdr,
        json={"subscription": {"endpoint": ep_dead, "keys": {"p256dh": p2, "auth": a2}}},
    ).status_code == 200

    # Consent record logged for push opt-in
    assert ConsentRecord.query.filter_by(salon_id=salon_a.id, channel="push", action="opt_in").count() == 2

    # Preview shows honest aggregate counts only (2 active members, 1 opted-in w/ 2 devices, 1 unsubscribed)
    prev = client.post(
        f"/api/salons/{salon_a.id}/updates/preview",
        headers=hdr_a,
        json={"title": "Festive Offer", "body": "15% off hair spa", "send_push": True},
    )
    assert prev.status_code == 200, prev.get_json()
    pdata = prev.get_json()
    assert pdata["email_codes_only"] is True
    assert pdata["inbox_recipients"] == 2
    assert pdata["push_recipients"] == 1
    assert pdata["push_active_devices"] == 2
    assert pdata["push_unsubscribed_customers"] == 1
    assert pdata["push_monthly_limit"] == 200
    assert "meera@example.com" not in json.dumps(pdata)

    # Dispatch Salon Alpha update: live device returns 201 Accepted, dead device returns 410 Gone
    calls = []

    def fake_push(*, endpoint, p256dh, auth, payload, cfg):
        calls.append(endpoint)
        if endpoint == ep_dead:
            return WebPushResult(ok=False, status_code=410, gone=True, error="Gone")
        return WebPushResult(ok=True, status_code=201)

    with patch("app.tasks.send_web_push", side_effect=fake_push):
        upd_res = client.post(
            f"/api/salons/{salon_a.id}/updates",
            headers=hdr_a,
            json={"title": "Festive Offer", "body": "15% off hair spa", "send_push": True, "is_public": True},
        )
    assert upd_res.status_code == 201, upd_res.get_json()
    upd_json = upd_res.get_json()
    assert upd_json["update"]["push_accepted_count"] == 1
    assert upd_json["update"]["push_unsubscribed_count"] == 1
    assert upd_json["update"]["push_failed_count"] == 0
    assert len(calls) == 2

    # Dead subscription auto-deactivated; live remains active
    sub_dead = PushSubscription.query.filter_by(endpoint=ep_dead).one()
    sub_live = PushSubscription.query.filter_by(endpoint=ep_live).one()
    assert sub_dead.is_active is False and sub_dead.deactivated_reason == "http_410"
    assert sub_live.is_active is True

    # Re-dispatching same update does NOT duplicate inbox items or push messages
    uid = __import__("uuid").UUID(upd_json["update"]["id"])
    calls.clear()
    with patch("app.tasks.send_web_push", side_effect=fake_push):
        dup = dispatch_salon_update(uid, salon_id=salon_a.id)
    assert dup["inbox_created"] == 0 and dup["queued"] == 0 and len(calls) == 0

    # Customer WITHOUT push enabled can still read the update in /api/customer/updates!
    inbox_no_push = client.get("/api/customer/updates", headers=cust_a2_hdr).get_json()
    assert inbox_no_push["unread_count"] == 1
    assert any(i["title"] == "Festive Offer" for i in inbox_no_push["items"])
    # Mark read works
    read_res = client.post("/api/customer/updates/read", headers=cust_a2_hdr, json={}).get_json()
    assert read_res["unread_count"] == 0

    # Salon B customer MUST NOT see Salon A's update!
    inbox_b = client.get("/api/customer/updates", headers=cust_b_hdr).get_json()
    assert inbox_b["unread_count"] == 0
    assert inbox_b["items"] == []

    # Monthly push limit defers extra sends
    salon_a.monthly_push_limit = 1  # already used 1 above!
    db.session.commit()
    with patch("app.tasks.send_web_push", side_effect=fake_push):
        limited = client.post(
            f"/api/salons/{salon_a.id}/updates",
            headers=hdr_a,
            json={"title": "Second Offer", "body": "Deferred by cap", "send_push": True},
        ).get_json()
    assert limited["delivery"]["deferred"] == 1
    assert limited["update"]["push_accepted_count"] == 0
    assert limited["update"]["push_queued_count"] == 1

    # Unsubscribing turns off push_ok and suppresses queued push messages
    unsub = client.post("/api/customer/push/unsubscribe", headers=cust_a_hdr, json={"all_devices": True})
    assert unsub.status_code == 200 and unsub.get_json()["push_ok"] is False
    assert Message.query.filter_by(salon_id=salon_a.id, channel="push", status="suppressed").count() >= 2
    assert ConsentRecord.query.filter_by(salon_id=salon_a.id, channel="push", action="opt_out").count() == 1


def test_reminders_use_inbox_and_web_push_never_email(app, make_salon, join_customer):
    now = datetime(2026, 5, 15, 10, 0, tzinfo=timezone.utc)
    salon, _ = make_salon(name="Studio Zen", winback_days=30)
    c_dict = join_customer(salon.id, name="Dev", email="dev@example.com", birthday="1995-05-15", marketing_ok=True)
    cid = __import__("uuid").UUID(c_dict["customer_id"])

    # Enable push + register a device + add a haircut service and old stamped visit
    prof = db.session.get(CustomerProfile, cid)
    prof.push_ok = True
    svc = SalonService(salon_id=salon.id, name="Haircut", category="Haircuts & Styling", price_minor=35000, reminder_days=20)
    db.session.add(svc)
    db.session.flush()
    prof.preferred_service_id = svc.id
    qr = DailyQr(salon_id=salon.id, local_date=now.date() - timedelta(days=45), token_hash="a" * 64, status="expired")
    db.session.add(qr)
    db.session.flush()
    db.session.add(Visit(salon_id=salon.id, customer_id=cid, daily_qr_id=qr.id, status="stamped", stamped_at=now - timedelta(days=45)))
    _, p1, a1 = _make_browser_sub()
    db.session.add(
        PushSubscription(
            salon_id=salon.id,
            customer_id=cid,
            endpoint="https://fcm.googleapis.com/fcm/send/dev-sub",
            endpoint_hash="b" * 64,
            p256dh=p1,
            auth=a1,
            is_active=True,
        )
    )
    db.session.commit()

    pushed = []

    def fake_push(*, endpoint, p256dh, auth, payload, cfg):
        pushed.append(payload)
        return WebPushResult(ok=True, status_code=201)

    with patch("app.tasks.send_web_push", side_effect=fake_push):
        stats = send_campaigns(now_utc=now, only_salon_id=salon.id)

    # Zero emails ever queued or sent for birthday, winback, or service reminders!
    assert Message.query.filter_by(salon_id=salon.id, channel="email").count() == 0
    kinds = {it.kind for it in CustomerInboxItem.query.filter_by(salon_id=salon.id, customer_id=cid).all()}
    assert kinds == {"birthday", "winback", "service_reminder"}
    assert stats["inbox_created"] == 3
    assert stats["push_accepted"] == 3
    assert len(pushed) == 3
    usage = db.session.get(SalonPushUsage, (salon.id, "2026-05"))
    assert usage is not None and usage.accepted_count == 3
