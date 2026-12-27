"""Tests for Phase 1: customer email-OTP accounts, HttpOnly cookies, card claiming, and permanent customer_badges."""
from unittest.mock import patch
from app.extensions import db
from app.models import AuditLog, Customer, CustomerBadge, CustomerProfile, Reward, StampLedger, utcnow


def test_customer_otp_signup_session_csrf_refresh_and_badge(app, client, make_salon):
    salon, _ = make_salon(name="Sharp Studio")
    sent_codes = []

    def fake_send(*, to, code, salon_name, purpose, ttl_minutes, **_kw):
        sent_codes.append((to, code, purpose))
        return True

    with patch("app.customer_auth.send_otp_email", side_effect=fake_send):
        r_req = client.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon.id),
                "name": "Meera",
                "email": "meera@example.com",
                "phone": "+919876543210",
                "birthday": "1996-05-15",
                "marketing_ok": True,
                "terms_accepted": True,
            },
        )
        assert r_req.status_code == 200, r_req.get_json()
        assert len(sent_codes) == 1
        code = sent_codes[0][1]
        # OTP must never be leaked in response JSON
        assert code not in str(r_req.get_json())

        # Resend cooldown triggers 429 immediately
        r_resend = client.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon.id),
                "name": "Meera",
                "email": "meera@example.com",
                "phone": "+919876543210",
                "birthday": "1996-05-15",
                "terms_accepted": True,
            },
        )
        assert r_resend.status_code == 429

        # Wrong OTP increments attempts; valid OTP succeeds
        r_bad = client.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon.id), "email": "meera@example.com", "code": "000000" if code != "000000" else "111111"},
        )
        assert r_bad.status_code == 401

        r_ok = client.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon.id), "email": "meera@example.com", "code": code},
        )
        assert r_ok.status_code == 201, r_ok.get_json()
        body = r_ok.get_json()
        csrf = body["csrf_token"]
        old_refresh = body["refresh_token"]
        assert body["customer"]["email_verified"] is True
        assert body["customer"]["loyalty_badge"] == "Bronze"

    # Bronze badge saved permanently in customer_badges
    cust = Customer.query.filter_by(salon_id=salon.id).one()
    badges = CustomerBadge.query.filter_by(customer_id=cust.id).all()
    assert [b.badge for b in badges] == ["Bronze"]

    # Cookie-authenticated /api/customer/card works without Bearer header
    r_card = client.get("/api/customer/card")
    assert r_card.status_code == 200
    card_data = r_card.get_json()
    assert card_data["member_code"] == cust.member_code
    assert card_data["badges"][0]["badge"] == "Bronze"
    assert card_data["badges"][0]["unlocked"] is True
    assert card_data["next_badge"] == "Silver"
    assert card_data["stamps_to_next_badge"] == 4

    # Cookie mutation without CSRF fails with 403
    assert client.patch("/api/customer/profile", json={"name": "Meera K"}).status_code == 403
    ok_patch = client.patch(
        "/api/customer/profile",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Meera K"},
    )
    assert ok_patch.status_code == 200 and ok_patch.get_json()["name"] == "Meera K"

    # Refresh token rotates and detects reuse
    r_ref = client.post("/api/customer/auth/refresh", json={"refresh_token": old_refresh})
    assert r_ref.status_code == 200
    new_refresh = r_ref.get_json()["refresh_token"]
    assert new_refresh != old_refresh
    assert client.post("/api/customer/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401
    assert AuditLog.query.filter_by(event_type="customer.auth.refresh_reused").count() == 1
    assert client.post("/api/customer/auth/refresh", json={"refresh_token": new_refresh}).status_code == 401


def test_otp_lockout_and_rate_limiting(app, client, make_salon):
    salon, _ = make_salon()
    sent = []

    def fake_send(*, to, code, **kw):
        sent.append(code)
        return True

    with patch("app.customer_auth.send_otp_email", side_effect=fake_send):
        client.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon.id),
                "name": "Lock",
                "email": "lock@example.com",
                "phone": "+919876543211",
                "birthday": "1995-03-10",
                "terms_accepted": True,
            },
        )
        real_code = sent[0]
        wrong = "999999" if real_code != "999999" else "888888"
        for i in range(4):
            res = client.post(
                "/api/customer/auth/verify-code",
                json={"salon_id": str(salon.id), "email": "lock@example.com", "code": wrong},
            )
            assert res.status_code == 401
        # 5th wrong attempt locks & consumes the code
        r5 = client.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon.id), "email": "lock@example.com", "code": wrong},
        )
        assert r5.status_code == 429
        # Even the right code is now rejected
        r_right = client.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon.id), "email": "lock@example.com", "code": real_code},
        )
        assert r_right.status_code == 401


def test_existing_card_holder_claims_account_and_redeem_preserves_badges(
    app, client, make_salon, make_staff, bearer_headers, join_customer
):
    salon, _ = make_salon(cooldown_hours=0, stamps_required=8)
    make_staff("owner@claim.test", role="owner", salon=salon)
    owner_h = bearer_headers("owner@claim.test")

    joined = join_customer(salon.id, name="Aarav", email="aarav@example.com")
    from datetime import datetime, timedelta, timezone
    from app.loyalty_service import scan_to_stamp_atomic
    from app.qr_service import ensure_daily_qr
    cust_row = db.session.get(Customer, __import__("uuid").UUID(joined["customer_id"]))
    base_t = utcnow() - timedelta(days=2)
    r = None
    for i in range(8):
        t = base_t + timedelta(hours=i * 2)
        _, q_tok = ensure_daily_qr(salon, now_utc=t)
        r, status = scan_to_stamp_atomic(
            salon=salon, customer=cust_row, qr_token=q_tok, latitude=12.9716, longitude=77.5946, now_utc=t
        )
        assert status == 200
    reward_id = r["reward_id"]

    # Redeem the reward -> MUST NOT remove Bronze, Silver, or Gold badges!
    red = client.post(f"/api/salons/{salon.id}/rewards/{reward_id}/redeem", headers=owner_h, json={})
    assert red.status_code == 200

    cust_id = joined["customer_id"]
    earned = {b.badge for b in CustomerBadge.query.filter_by(customer_id=__import__("uuid").UUID(cust_id)).all()}
    assert earned == {"Bronze", "Silver", "Gold"}

    # Claim existing card via legacy /card#<token> URL on an isolated customer client (no owner cookie)
    cust_client = app.test_client()
    sent = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (sent.append(kw), True)[1]):
        r_claim = cust_client.post(
            "/api/customer/auth/claim/request-code",
            json={"token": f"http://localhost:3000/card#{joined['token']}"},
        )
        assert r_claim.status_code == 200, r_claim.get_json()
        assert sent[0]["to"] == "aarav@example.com"
        assert sent[0]["purpose"] == "claim"
        code = sent[0]["code"]

        r_ver = cust_client.post(
            "/api/customer/auth/verify-code",
            json={"token": joined["token"], "code": code},
        )
        assert r_ver.status_code == 200, r_ver.get_json()
        assert r_ver.get_json()["customer"]["id"] == cust_id
        assert r_ver.get_json()["customer"]["lifetime_stamps"] == 8

    # Customer cookie CANNOT access staff/owner endpoints; owner JWT CANNOT access customer endpoints
    assert cust_client.get(f"/api/salons/{salon.id}/overview").status_code == 401
    assert cust_client.get(f"/api/salons/{salon.id}/settings").status_code == 403
    assert app.test_client().get("/api/customer/card", headers=owner_h).status_code == 401

    # Customer sees all 3 permanently unlocked badges + redeemed reward preserved
    b_res = cust_client.get("/api/customer/badges").get_json()
    unlocked_names = [b["badge"] for b in b_res["badges"] if b["unlocked"]]
    assert unlocked_names == ["Bronze", "Silver", "Gold"]
    assert b_res["next_badge"] == "VIP"
    assert b_res["stamps_to_next_badge"] == 8
    rew_res = cust_client.get("/api/customer/rewards").get_json()
    assert len(rew_res["items"]) == 1 and rew_res["items"][0]["status"] == "redeemed"


def test_customer_badge_backfill_unique_constraint(app, make_salon, join_customer):
    salon, _ = make_salon()
    joined = join_customer(salon.id, name="Backfill", email="backfill@example.com")
    cid = __import__("uuid").UUID(joined["customer_id"])
    # Duplicate Bronze row violates UNIQUE(customer_id, badge)
    db.session.add(CustomerBadge(customer_id=cid, salon_id=salon.id, badge="Bronze", unlocked_at=utcnow()))
    import pytest
    with pytest.raises(Exception):
        db.session.commit()
    db.session.rollback()
