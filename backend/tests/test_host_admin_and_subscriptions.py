"""Tests for isolated singleton Host Admin (2FA, recovery, CSRF, audit, CSV) & Razorpay Subscriptions (owners only)."""
import csv
import hashlib
import hmac
import io
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.extensions import db
from app.models import HostAdmin, HostAdminAuditLog, SalonSubscription, SubscriptionPayment
from app.qr_service import ensure_daily_qr
from app.security import hash_password
from app.subscriptions import reconcile_pending_orders
from app.totp import totp_code_for_step


def _create_host(email="host@internal.test", password="SuperStrongHostPassword!99"):
    h = HostAdmin(id="host", email=email, password_hash=hash_password(password))
    db.session.add(h)
    db.session.commit()
    return email, password


def _login_host_with_2fa(client, email, password):
    # Step 1: password
    r1 = client.post("/api/host-admin/auth/login", json={"email": email, "password": password})
    assert r1.status_code == 200, r1.get_json()
    b1 = r1.get_json()
    assert b1["mfa_setup_required"] is True
    ch = b1["challenge_token"]

    # Step 2: TOTP setup & confirm
    s = client.post("/api/host-admin/auth/totp/setup", json={"challenge_token": ch})
    assert s.status_code == 200
    secret = s.get_json()["secret"]
    step = int(time.time() // 30)
    code = totp_code_for_step(secret, step)

    c = client.post("/api/host-admin/auth/totp/confirm", json={"challenge_token": ch, "code": code})
    assert c.status_code == 200, c.get_json()
    cb = c.get_json()
    assert len(cb["recovery_codes"]) == 10
    csrf = cb["csrf_token"]
    return secret, cb["recovery_codes"], csrf, step


def _sign_webhook(raw: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def test_singleton_host_2fa_replay_recovery_and_owner_refusal(app, client, make_salon, make_staff, bearer_headers):
    salon, *_ = make_salon(name="=Evil Salon")
    make_staff("owner@salon.test", role="owner", salon=salon)
    make_staff("desk@salon.test", role="staff", salon=salon)
    owner_h = bearer_headers("owner@salon.test")

    # Owner is strictly refused from every host-admin endpoint
    assert client.get("/api/host-admin/salons", headers=owner_h).status_code == 401
    assert client.get("/api/host-admin/exports/salons.csv", headers=owner_h).status_code == 401

    # CLI singleton refuses a second host account
    runner = app.test_cli_runner()
    r_cli1 = runner.invoke(args=["create-host-admin", "--email", "host@internal.test"], input="SuperStrongHostPassword!99\nSuperStrongHostPassword!99\n")
    assert r_cli1.exit_code == 0, r_cli1.output
    r_cli2 = runner.invoke(args=["create-host-admin", "--email", "other@internal.test"], input="AnotherStrongPassword!99\nAnotherStrongPassword!99\n")
    assert r_cli2.exit_code != 0

    # First login forces 2FA setup and returns 10 recovery codes
    secret, recovery_codes, csrf, used_step = _login_host_with_2fa(client, "host@internal.test", "SuperStrongHostPassword!99")

    # CSRF is enforced on cookie-authenticated state-changing requests
    bad_csrf = client.post(
        f"/api/host-admin/salons/{salon.id}/subscription",
        json={"action": "grant", "days": 30, "reason": "test", "confirmed": True},
    )
    assert bad_csrf.status_code == 403

    # Replay of same TOTP code step is rejected
    r_pw2 = client.post("/api/host-admin/auth/login", json={"email": "host@internal.test", "password": "SuperStrongHostPassword!99"})
    ch2 = r_pw2.get_json()["challenge_token"]
    replay = client.post("/api/host-admin/auth/verify-2fa", json={"challenge_token": ch2, "code": totp_code_for_step(secret, used_step)})
    assert replay.status_code == 401

    # Recovery code works ONCE, then is rejected
    rc = recovery_codes[0]
    ok_rc = client.post("/api/host-admin/auth/verify-2fa", json={"challenge_token": ch2, "recovery_code": rc})
    assert ok_rc.status_code == 200
    csrf = ok_rc.get_json()["csrf_token"]
    reuse_rc = client.post("/api/host-admin/auth/verify-2fa", json={"challenge_token": ch2, "recovery_code": rc})
    assert reuse_rc.status_code == 401

    # Grant / CSV export (formula injection neutralized, no password/secrets)
    hdr = {"X-CSRF-Token": csrf}
    gr = client.post(
        f"/api/host-admin/salons/{salon.id}/subscription",
        headers=hdr,
        json={"action": "grant", "days": 30, "reason": "Launch grant", "confirmed": True},
    )
    assert gr.status_code == 200
    assert gr.get_json()["subscription"]["status"] == "active"

    csv_resp = client.get("/api/host-admin/exports/salons.csv")
    assert csv_resp.status_code == 200
    assert "no-store" in csv_resp.headers["Cache-Control"]
    rows = list(csv.DictReader(io.StringIO(csv_resp.get_data(as_text=True))))
    assert rows[0]["salon_name"].startswith("'=Evil Salon")
    assert "password" not in csv_resp.get_data(as_text=True).lower()
    assert HostAdminAuditLog.query.filter_by(action="export.salons_csv").count() == 1


def test_revoke_and_expire_pause_stamps_and_updates_while_keeping_cards(
    app, client, make_salon, make_staff, join_customer, bearer_headers, customer_headers
):
    salon, _ = make_salon(name="Velvet Studio", latitude=12.9716, longitude=77.5946, geofence_radius_meters=200)
    _, qr_token = ensure_daily_qr(salon)
    make_staff("owner@velvet.test", role="owner", salon=salon)
    joined = join_customer(salon.id, name="Priya", email="priya@velvet.test")
    cust_token = joined["token"]
    cust_h, _ = customer_headers(salon.id, name="Maya", email="maya@velvet.test")
    email, pw = _create_host()
    _, _, csrf, _ = _login_host_with_2fa(client, email, pw)
    hdr = {"X-CSRF-Token": csrf}

    # Revoke immediately -> requires confirmation & reason
    assert client.post(
        f"/api/host-admin/salons/{salon.id}/subscription",
        headers=hdr,
        json={"action": "revoke", "reason": "chargeback", "confirmed": False},
    ).status_code == 400
    rv = client.post(
        f"/api/host-admin/salons/{salon.id}/subscription",
        headers=hdr,
        json={"action": "revoke", "reason": "Chargeback review", "confirmed": True},
    )
    assert rv.status_code == 200
    assert rv.get_json()["subscription"]["status"] == "revoked"

    # Customer card remains intact & readable, while NEW stamps are paused (403 subscription_paused)
    card = client.post("/api/card", json={"token": cust_token})
    assert card.status_code == 200
    scan = client.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": qr_token, "latitude": 12.9716, "longitude": 77.5946, "accuracy_meters": 10},
    )
    assert scan.status_code == 403, scan.get_json()
    assert scan.get_json()["code"] == "subscription_paused"

    # Owner email updates paused while revoked
    owner_h = bearer_headers("owner@velvet.test")
    upd = client.post(
        f"/api/salons/{salon.id}/updates",
        headers=owner_h,
        json={"title": "Offer", "body": "20% off", "send_email": True, "send_sms": False},
    )
    assert upd.status_code == 403
    assert upd.get_json()["code"] == "subscription_paused"

    # Restore -> stamps work again
    rs = client.post(
        f"/api/host-admin/salons/{salon.id}/subscription",
        headers=hdr,
        json={"action": "restore", "days": 15, "reason": "Resolved with owner", "confirmed": True},
    )
    assert rs.status_code == 200
    assert rs.get_json()["subscription"]["status"] == "active"

    # Expire via expires_at in past -> also pauses new stamps
    sub = db.session.get(SalonSubscription, salon.id)
    sub.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.session.commit()
    scan2 = client.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": qr_token, "latitude": 12.9716, "longitude": 77.5946, "accuracy_meters": 10},
    )
    assert scan2.status_code == 403, scan2.get_json()
    assert scan2.get_json()["code"] == "subscription_paused"


def test_razorpay_owner_only_billing_webhooks_revoked_hold_and_reconcile(
    app, client, make_salon, make_staff, join_customer, bearer_headers
):
    app.config["RAZORPAY_KEY_ID"] = "rzp_test_key"
    app.config["RAZORPAY_KEY_SECRET"] = "rzp_test_secret"
    app.config["RAZORPAY_WEBHOOK_SECRET"] = "whsec_test_123456"
    app.config["PREMIUM_PRICE_PAISE"] = 49900
    app.config["PREMIUM_PERIOD_DAYS"] = 30

    salon, _ = make_salon(name="Aura Salon")
    make_staff("owner@aura.test", role="owner", salon=salon)
    make_staff("staff@aura.test", role="staff", salon=salon)
    cust_tok = join_customer(salon.id, name="Rohan", email="rohan@aura.test")["token"]

    # Staff & customers MUST be refused from billing (charged ONLY to owners!)
    assert client.post(f"/api/salons/{salon.id}/billing/create-order", headers={"X-Member-Token": cust_tok}).status_code in (401, 403)
    staff_h = bearer_headers("staff@aura.test")
    assert client.post(f"/api/salons/{salon.id}/billing/create-order", headers=staff_h).status_code == 403
    client.delete_cookie("lf_access")
    owner_h = bearer_headers("owner@aura.test")

    # Server ignores browser-submitted price & sets 49900 paise
    with patch("app.subscriptions._razorpay_request", return_value={"id": "order_test_001"}) as mock_rzp:
        co = client.post(
            f"/api/salons/{salon.id}/billing/create-order",
            headers=owner_h,
            json={"amount_paise": 100, "period_days": 999},
        )
    assert co.status_code == 201
    assert co.get_json()["amount_paise"] == 49900
    assert mock_rzp.call_args[0][2]["amount"] == 49900

    # Browser polling status NEVER activates Premium
    st = client.get(f"/api/salons/{salon.id}/billing/status?order_id=order_test_001", headers=owner_h)
    assert st.get_json()["subscription"]["status"] == "free"

    # Forged webhook signature -> 400
    paid_payload = json.dumps({
        "event": "order.paid",
        "payload": {
            "order": {"entity": {"id": "order_test_001", "amount": 49900, "currency": "INR"}},
            "payment": {"entity": {"id": "pay_test_001", "order_id": "order_test_001", "amount": 49900, "currency": "INR"}},
        },
    }).encode("utf-8")
    forged = client.post("/api/webhooks/razorpay", data=paid_payload, content_type="application/json", headers={"X-Razorpay-Signature": "deadbeef", "x-razorpay-event-id": "evt_1"})
    assert forged.status_code == 400

    # Valid signed webhook activates Premium
    sig = _sign_webhook(paid_payload, "whsec_test_123456")
    ok = client.post("/api/webhooks/razorpay", data=paid_payload, content_type="application/json", headers={"X-Razorpay-Signature": sig, "x-razorpay-event-id": "evt_1"})
    assert ok.status_code == 200
    assert ok.get_json()["outcome"] == "activated"
    exp_after_first = db.session.get(SalonSubscription, salon.id).expires_at

    # Duplicate webhook returns 200 duplicate without double-extending!
    dup = client.post("/api/webhooks/razorpay", data=paid_payload, content_type="application/json", headers={"X-Razorpay-Signature": sig, "x-razorpay-event-id": "evt_1"})
    assert dup.status_code == 200
    assert dup.get_json()["status"] == "duplicate"
    assert db.session.get(SalonSubscription, salon.id).expires_at == exp_after_first

    # Out-of-order payment.failed must NOT overwrite captured payment
    fail_payload = json.dumps({
        "event": "payment.failed",
        "payload": {"payment": {"entity": {"id": "pay_fail_1", "order_id": "order_test_001", "error_code": "BAD_CARD"}}},
    }).encode("utf-8")
    fp = client.post("/api/webhooks/razorpay", data=fail_payload, content_type="application/json", headers={"X-Razorpay-Signature": _sign_webhook(fail_payload, "whsec_test_123456"), "x-razorpay-event-id": "evt_fail"})
    assert fp.status_code == 200
    assert db.session.get(SubscriptionPayment, SubscriptionPayment.query.filter_by(razorpay_order_id="order_test_001").first().id).status == "captured"

    # Refund flags needs_review
    ref_payload = json.dumps({
        "event": "refund.processed",
        "payload": {"refund": {"entity": {"id": "rfnd_001", "payment_id": "pay_test_001"}}},
    }).encode("utf-8")
    rf = client.post("/api/webhooks/razorpay", data=ref_payload, content_type="application/json", headers={"X-Razorpay-Signature": _sign_webhook(ref_payload, "whsec_test_123456"), "x-razorpay-event-id": "evt_ref"})
    assert rf.status_code == 200
    pay_row = SubscriptionPayment.query.filter_by(razorpay_order_id="order_test_001").first()
    assert pay_row.status == "refunded"
    assert pay_row.needs_review is True

    # Revoked salon: late captured webhook (and reconcile) MUST NOT undo revocation!
    sub = db.session.get(SalonSubscription, salon.id)
    sub.status = "revoked"
    db.session.add(SubscriptionPayment(salon_id=salon.id, razorpay_order_id="order_rev_002", amount_paise=49900, currency="INR", period_days=30, status="created"))
    db.session.commit()

    rec = reconcile_pending_orders(fetcher=lambda oid: {"items": [{"id": "pay_rev_002", "status": "captured", "amount": 49900, "currency": "INR"}]})
    assert rec["held_revoked"] == 1
    assert db.session.get(SalonSubscription, salon.id).status == "revoked"
    assert SubscriptionPayment.query.filter_by(razorpay_order_id="order_rev_002").first().needs_review is True
