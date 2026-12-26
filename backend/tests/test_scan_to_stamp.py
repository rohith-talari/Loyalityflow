"""Tests for direct scan-to-stamp, 60-min QR expiry, geofence, cooldown, idempotency, referrals & badge thresholds."""
import importlib
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
import pytest
import app.config as config_mod
from app.extensions import db
from app.loyalty_service import LoyaltyError, scan_to_stamp_atomic
from app.models import AuditLog, Customer, CustomerBadge, DailyQr, ReferralAward, StampLedger, Visit
from app.qr_service import current_qr_window, ensure_daily_qr, salon_today, validate_daily_token
from app.tasks import rotate_daily_qrs


def _qr_token(client, salon_id):
    from app.models import Salon
    salon = db.session.get(Salon, salon_id)
    _, raw = ensure_daily_qr(salon)
    return raw


def test_60_minute_qr_rotation_and_expired_410_and_removed_legacy_endpoints(app, client, make_salon, customer_headers):
    s_east, _ = make_salon(name="East Salon", timezone="Pacific/Kiritimati")
    s_west, _ = make_salon(name="West Salon", timezone="Pacific/Honolulu")
    t0 = datetime(2026, 6, 15, 12, 10, tzinfo=timezone.utc)
    assert salon_today(s_east, t0).isoformat() == "2026-06-16"
    assert salon_today(s_west, t0).isoformat() == "2026-06-15"

    qr1, raw1 = ensure_daily_qr(s_east, now_utc=t0)
    assert int((qr1.expires_at - qr1.window_start).total_seconds()) == 3600
    assert validate_daily_token(s_east, raw1, now_utc=t0 + timedelta(minutes=49)) is not None

    t_next = t0 + timedelta(minutes=55)
    qr2, raw2 = ensure_daily_qr(s_east, now_utc=t_next)
    assert qr2.id != qr1.id and raw2 != raw1
    assert validate_daily_token(s_east, raw1, now_utc=t_next) is None

    s_in, _ = make_salon(name="India Salon", timezone="Asia/Kolkata")
    ld, ws, ex, ttl = current_qr_window(s_in, datetime(2026, 6, 15, 12, 45, tzinfo=timezone.utc))
    assert ttl == 60 and int((ex - ws).total_seconds()) == 3600 and ld.isoformat() == "2026-06-15"

    c_headers, _ = customer_headers(s_in.id, email="exp@india.test")
    tok = _qr_token(client, s_in.id)
    active = DailyQr.query.filter_by(salon_id=s_in.id, status="active").one()
    active.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    db.session.commit()
    assert rotate_daily_qrs()["expired"] >= 1

    # Expired 60-min QR rejected with 410
    res = client.post(
        "/api/customer/scan",
        headers=c_headers,
        json={"salon_id": str(s_in.id), "qr_token": tok, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert res.status_code == 410
    assert res.get_json()["code"] == "qr_expired"

    # Legacy pending-visit, approve/reject, and staff scan endpoints are gone (404)
    assert client.post("/api/checkins", json={}).status_code == 404
    assert client.get(f"/api/salons/{s_in.id}/pending-visits").status_code == 404
    assert client.post(f"/api/salons/{s_in.id}/scan", json={}).status_code == 404
    assert client.post(f"/api/salons/{s_in.id}/visits/00000000-0000-0000-0000-000000000000/approve", json={}).status_code == 404
    assert client.post(f"/api/salons/{s_in.id}/visits/00000000-0000-0000-0000-000000000000/reject", json={}).status_code == 404


def test_geofence_out_of_range_and_missing_location(app, client, make_salon, customer_headers):
    s_noloc, _ = make_salon(name="No Loc", latitude=None, longitude=None)
    c_noloc, _ = customer_headers(s_noloc.id, email="noloc@example.com")
    r_noloc = client.post(
        "/api/customer/scan",
        headers=c_noloc,
        json={"salon_id": str(s_noloc.id), "qr_token": _qr_token(client, s_noloc.id), "latitude": 12.9716, "longitude": 77.5946},
    )
    assert r_noloc.status_code == 409 and r_noloc.get_json()["code"] == "salon_location_not_set"

    salon, _ = make_salon(name="Geo Salon", latitude=12.9716, longitude=77.5946, geofence_radius_meters=100)
    c_h, _ = customer_headers(salon.id, email="geo@example.com")
    tok = _qr_token(client, salon.id)

    # Missing coordinates -> 400
    r_missing = client.post("/api/customer/scan", headers=c_h, json={"salon_id": str(salon.id), "qr_token": tok})
    assert r_missing.status_code == 400 and r_missing.get_json()["code"] == "invalid_location"

    # ~350 m north -> 403 out_of_range
    r_far = client.post(
        "/api/customer/scan",
        headers=c_h,
        json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 12.9748, "longitude": 77.5946},
    )
    assert r_far.status_code == 403 and r_far.get_json()["code"] == "out_of_range"
    assert r_far.get_json()["distance_meters"] > 100

    # ~40 m away -> 200 stamped!
    r_ok = client.post(
        "/api/customer/scan",
        headers=c_h,
        json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 12.9719, "longitude": 77.5946, "accuracy_meters": 12},
    )
    assert r_ok.status_code == 200
    body = r_ok.get_json()
    assert body["status"] == "stamped" and body["stamps"] == 1 and body["already_stamped"] is False
    assert body["distance_meters"] < 100


def test_double_scan_idempotency_and_20h_cooldown(app, client, make_salon, customer_headers):
    salon, _ = make_salon(cooldown_hours=20, latitude=12.9716, longitude=77.5946)
    c_h, cust = customer_headers(salon.id, email="dbl@example.com")
    tok = _qr_token(client, salon.id)

    # First scan succeeds
    r1 = client.post(
        "/api/customer/scan",
        headers={**c_h, "Idempotency-Key": "scan-1"},
        json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert r1.status_code == 200 and r1.get_json()["stamps"] == 1

    # Double scan with a DIFFERENT idempotency key on the SAME 60-min QR returns idempotent 200 (still 1 stamp!)
    r2 = client.post(
        "/api/customer/scan",
        headers={**c_h, "Idempotency-Key": "scan-2"},
        json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert r2.status_code == 200
    assert r2.get_json()["already_stamped"] is True and r2.get_json()["stamps"] == 1
    assert StampLedger.query.filter_by(entry_type="visit_stamp").count() == 1

    # 19h59m later on a NEW QR window -> 409 cooldown_active
    customer_row = db.session.get(Customer, __import__("uuid").UUID(cust["id"]))
    t0 = Visit.query.filter_by(customer_id=customer_row.id).one().stamped_at
    t_early = t0 + timedelta(hours=19, minutes=59)
    _, raw_early = ensure_daily_qr(salon, now_utc=t_early)
    with pytest.raises(LoyaltyError) as exc:
        scan_to_stamp_atomic(
            salon=salon,
            customer=customer_row,
            qr_token=raw_early,
            latitude=12.9716,
            longitude=77.5946,
            now_utc=t_early,
        )
    assert exc.value.status == 409 and exc.value.code == "cooldown_active"

    # 20h01m later -> succeeds!
    t_ok = t0 + timedelta(hours=20, minutes=1)
    _, raw_ok = ensure_daily_qr(salon, now_utc=t_ok)
    body_ok, status_ok = scan_to_stamp_atomic(
        salon=salon,
        customer=customer_row,
        qr_token=raw_ok,
        latitude=12.9716,
        longitude=77.5946,
        now_utc=t_ok,
    )
    assert status_ok == 200 and body_ok["stamps"] == 2


def test_badge_thresholds_0_4_8_16_and_referral_on_first_stamp_only(app, client, make_salon, customer_headers):
    salon, _ = make_salon(cooldown_hours=0, stamps_required=8, referral_bonus_stamps=1)
    alice_h, alice = customer_headers(salon.id, name="Alice", email="alice@b.test")
    alice_id = __import__("uuid").UUID(alice["id"])
    alice_row = db.session.get(Customer, alice_id)

    # At signup: Bronze only
    assert [b.badge for b in CustomerBadge.query.filter_by(customer_id=alice_id).all()] == ["Bronze"]

    base_t = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
    for step in range(1, 17):
        t = base_t + timedelta(hours=step * 2)
        _, tok = ensure_daily_qr(salon, now_utc=t)
        res, _ = scan_to_stamp_atomic(
            salon=salon,
            customer=alice_row,
            qr_token=tok,
            latitude=12.9716,
            longitude=77.5946,
            now_utc=t,
        )
        if step == 4:
            assert "Silver" in res["newly_unlocked_badges"]
            assert res["loyalty_badge"] == "Silver"
        if step == 8:
            assert "Gold" in res["newly_unlocked_badges"]
            assert res["reward_unlocked"] is True
        if step == 16:
            assert "VIP" in res["newly_unlocked_badges"]
            assert res["loyalty_badge"] == "VIP"

    earned = {b.badge for b in CustomerBadge.query.filter_by(customer_id=alice_id).all()}
    assert earned == {"Bronze", "Silver", "Gold", "VIP"}

    # Bob signs up with Alice's referral code; Alice gets +1 bonus ONLY on Bob's first scan
    alice_card = client.get("/api/customer/card", headers=alice_h).get_json()
    bob_h, bob = customer_headers(salon.id, name="Bob", email="bob@b.test", ref=alice_card["referral_code"])
    assert ReferralAward.query.count() == 0

    t_bob1 = base_t + timedelta(hours=40)
    _, bob_tok1 = ensure_daily_qr(salon, now_utc=t_bob1)
    bob_row = db.session.get(Customer, __import__("uuid").UUID(bob["id"]))
    b1, _ = scan_to_stamp_atomic(
        salon=salon, customer=bob_row, qr_token=bob_tok1, latitude=12.9716, longitude=77.5946, now_utc=t_bob1
    )
    assert b1["referral_bonus_awarded"] is True and ReferralAward.query.count() == 1

    t_bob2 = base_t + timedelta(hours=42)
    _, bob_tok2 = ensure_daily_qr(salon, now_utc=t_bob2)
    b2, _ = scan_to_stamp_atomic(
        salon=salon, customer=bob_row, qr_token=bob_tok2, latitude=12.9716, longitude=77.5946, now_utc=t_bob2
    )
    assert b2["referral_bonus_awarded"] is False and ReferralAward.query.count() == 1


def test_database_url_normalizes_postgres_schemes():
    try:
        for raw_url, expected in [
            ("postgres://u:p@host:5432/db", "postgresql+psycopg://u:p@host:5432/db"),
            ("postgresql://u:p@host:5432/db", "postgresql+psycopg://u:p@host:5432/db"),
            ("postgresql+psycopg://u:p@host:5432/db", "postgresql+psycopg://u:p@host:5432/db"),
            ("sqlite:///local.db", "sqlite:///local.db"),
        ]:
            with patch.dict(os.environ, {"DATABASE_URL": raw_url}, clear=False):
                reloaded = importlib.reload(config_mod)
                assert reloaded.Config.SQLALCHEMY_DATABASE_URI == expected
    finally:
        importlib.reload(config_mod)


def test_qr_url_uses_env_var_and_rejects_missing_or_localhost_in_prod(
    app, client, make_salon, make_staff, bearer_headers, customer_headers
):
    salon, _ = make_salon(name="Velvet Hair", reward_name="Free blowout", latitude=12.9716, longitude=77.5946)
    make_staff("owner@velvet-qr.test", role="owner", salon=salon)
    owner_h = bearer_headers("owner@velvet-qr.test")

    # Unauthenticated display-qr MUST be rejected (401)
    assert app.test_client().get(f"/api/salons/{salon.id}/display-qr").status_code == 401

    # Custom customer base URL from config/env is encoded into the QR scan_url
    prev_cust = app.config["PUBLIC_CUSTOMER_BASE_URL"]
    prev_front = app.config["PUBLIC_FRONTEND_BASE_URL"]
    try:
        app.config["PUBLIC_CUSTOMER_BASE_URL"] = "https://stamps.velvethair.example"
        app.config["PUBLIC_FRONTEND_BASE_URL"] = ""
        disp = client.get(f"/api/salons/{salon.id}/display-qr", headers=owner_h)
        assert disp.status_code == 200
        scan_url = disp.get_json()["scan_url"]
        assert scan_url.startswith(f"https://stamps.velvethair.example/scan?salon={salon.id}&token=")

        # Unset URL returns 503 instead of falling back to localhost
        app.config["PUBLIC_CUSTOMER_BASE_URL"] = ""
        missing = client.get(f"/api/salons/{salon.id}/display-qr", headers=owner_h)
        assert missing.status_code == 503
        assert missing.get_json()["code"] == "customer_url_not_configured"
    finally:
        app.config["PUBLIC_CUSTOMER_BASE_URL"] = prev_cust
        app.config["PUBLIC_FRONTEND_BASE_URL"] = prev_front

    # Production validation rejects missing or localhost PUBLIC_CUSTOMER_BASE_URL
    base_prod = {
        "ENV": "production",
        "SECRET_KEY": "a" * 40,
        "JWT_SECRET_KEY": "b" * 40,
        "COOKIE_SECURE": True,
        "FRONTEND_ORIGINS": ["https://stamps.velvethair.example"],
        "EMAIL_PROVIDER": "brevo",
        "BREVO_API_KEY": "xkeysib-test-key",
        "EMAIL_FROM": "noreply@velvethair.example",
    }
    for bad_url in ["", "http://stamps.velvethair.example", "https://localhost:3000", "https://127.0.0.1:3000"]:
        with pytest.raises(RuntimeError):
            config_mod.Config.validate_for_runtime({**base_prod, "PUBLIC_CUSTOMER_BASE_URL": bad_url})
    config_mod.Config.validate_for_runtime({**base_prod, "PUBLIC_CUSTOMER_BASE_URL": "https://stamps.velvethair.example"})

    # Scan response includes salon_name, timezone, and program_reward_name for the single success screen
    c_h, _ = customer_headers(salon.id, email="meta@velvet.test")
    tok = _qr_token(client, salon.id)
    r_ok = client.post(
        "/api/customer/scan",
        headers=c_h,
        json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert r_ok.status_code == 200
    body = r_ok.get_json()
    assert body["salon_name"] == "Velvet Hair"
    assert body["timezone"] == salon.timezone
    assert body["program_reward_name"] == "Free blowout"
