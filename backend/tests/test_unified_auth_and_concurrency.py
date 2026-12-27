"""Tests for unified email-first auth (no existence leak), 1-tap join, auto-switch scan, DB uniqueness & concurrency."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import os
import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.loyalty_service import scan_to_stamp_atomic
from app.models import Customer, StampLedger, Visit
from app.qr_service import ensure_daily_qr


def test_email_first_no_leak_welcome_back_new_signup_and_one_tap_join(app, make_salon):
    salon_a, _ = make_salon(name="Salon One", cooldown_hours=0, latitude=17.44, longitude=78.39)
    salon_b, _ = make_salon(name="Salon Two", cooldown_hours=0, latitude=17.44, longitude=78.39)
    salon_c, _ = make_salon(name="Salon Hidden", cooldown_hours=0, latitude=17.44, longitude=78.39)

    c = app.test_client()
    sent_codes = []

    def fake_send(*, to, code, **kw):
        sent_codes.append((to, code))
        return True

    # 1. Brand-new user calls email-first start/request-code.
    with patch("app.customer_auth.send_otp_email", side_effect=fake_send):
        r_new_req = c.post(
            "/api/customer/auth/start/request-code",
            json={"email": "kiran@example.com", "salon_id": str(salon_a.id)},
        )
    assert r_new_req.status_code == 200
    assert r_new_req.get_json()["status"] == "code_sent"
    code_new = sent_codes[-1][1]

    # Verify OTP -> returns status="new" with onboarding token (no account/card created yet).
    r_new_ver = c.post(
        "/api/customer/auth/start/verify-code",
        json={"email": "kiran@example.com", "code": code_new, "salon_id": str(salon_a.id)},
    )
    assert r_new_ver.status_code == 200
    body_new = r_new_ver.get_json()
    assert body_new["status"] == "new" and body_new["welcome_back"] is False
    ob_tok = body_new["onboarding_token"]

    # Complete signup with mandatory details.
    r_cmp = c.post(
        "/api/customer/auth/start/complete",
        json={
            "onboarding_token": ob_tok,
            "salon_id": str(salon_a.id),
            "name": "Kiran",
            "phone": "+919876543210",
            "birthday": "1996-05-15",
            "terms_accepted": True,
        },
    )
    assert r_cmp.status_code == 201, r_cmp.get_json()
    acct_id = r_cmp.get_json()["account_id"]
    tok_a_auth = {"Authorization": f"Bearer {r_cmp.get_json()['access_token']}"}
    assert r_cmp.get_json()["customer"]["loyalty_badge"] == "Bronze"

    # 2. Compact /me reports has_salon_card=True at Salon A and False at Salon B.
    assert c.get(f"/api/customer/auth/me?compact=1&salon={salon_a.id}", headers=tok_a_auth).get_json()["has_salon_card"] is True
    assert c.get(f"/api/customer/auth/me?compact=1&salon={salon_b.id}", headers=tok_a_auth).get_json()["has_salon_card"] is False

    # 3. Scanning Salon B QR before joining returns 409 not_joined_salon (NOT 403 salon_mismatch).
    with app.app_context():
        _, qr_a = ensure_daily_qr(salon_a)
        _, qr_b = ensure_daily_qr(salon_b)

    r_not_joined = c.post(
        "/api/customer/scan",
        headers=tok_a_auth,
        json={"salon_id": str(salon_b.id), "qr_token": qr_b, "latitude": 17.44, "longitude": 78.39},
    )
    assert r_not_joined.status_code == 409
    assert r_not_joined.get_json()["code"] == "not_joined_salon"

    # 4. One-tap join at Salon B (no second signup/OTP) + repeat tap is idempotent!
    r_join_b = c.post("/api/customer/auth/join-salon", headers=tok_a_auth, json={"salon_id": str(salon_b.id)})
    assert r_join_b.status_code == 201 and r_join_b.get_json()["status"] == "joined"
    assert r_join_b.get_json()["account_id"] == acct_id
    tok_b_auth = {"Authorization": f"Bearer {r_join_b.get_json()['access_token']}"}

    r_join_b_again = c.post("/api/customer/auth/join-salon", headers=tok_a_auth, json={"salon_id": str(salon_b.id)})
    assert r_join_b_again.status_code == 200 and r_join_b_again.get_json()["status"] == "already_member"

    # 5. Stamp at Salon B, then scan Salon A using Salon B's token -> auto-switches & stamps Salon A!
    s_b = c.post(
        "/api/customer/scan",
        headers=tok_b_auth,
        json={"salon_id": str(salon_b.id), "qr_token": qr_b, "latitude": 17.44, "longitude": 78.39},
    )
    assert s_b.status_code == 200 and s_b.get_json()["stamps"] == 1

    s_a = c.post(
        "/api/customer/scan",
        headers=tok_b_auth,
        json={"salon_id": str(salon_a.id), "qr_token": qr_a, "latitude": 17.44, "longitude": 78.39},
    )
    assert s_a.status_code == 200 and s_a.get_json()["stamps"] == 1
    assert s_a.get_json().get("switched_salon") is True

    # 6. My Cards lists ONLY Salon A and Salon B (never unjoined Salon C).
    mine = c.get("/api/customer/my-salons", headers=tok_b_auth).get_json()["salons"]
    assert {s["salon_id"] for s in mine} == {str(salon_a.id), str(salon_b.id)}
    assert str(salon_c.id) not in {s["salon_id"] for s in mine}

    # 7. Existing email calling start/request-code gets identical generic 200, then "Welcome back" after OTP!
    # Simulate waiting past the 60s resend cooldown.
    app.extensions["redis"].delete("otp_resend:start:kiran@example.com")
    c2 = app.test_client()
    sent_codes.clear()
    with patch("app.customer_auth.send_otp_email", side_effect=fake_send):
        r_exist_req = c2.post(
            "/api/customer/auth/start/request-code",
            json={"email": "kiran@example.com", "salon_id": str(salon_c.id)},
        )
    assert r_exist_req.status_code == 200
    assert r_exist_req.get_json()["status"] == "code_sent"
    # Same generic keys (no leak!).
    assert set(r_exist_req.get_json().keys()) == set(r_new_req.get_json().keys())

    r_exist_ver = c2.post(
        "/api/customer/auth/start/verify-code",
        json={"email": "kiran@example.com", "code": sent_codes[-1][1], "salon_id": str(salon_c.id)},
    )
    assert r_exist_ver.status_code == 200
    eb = r_exist_ver.get_json()
    assert eb["status"] == "existing" and eb["welcome_back"] is True and eb["has_salon_card"] is False

    # 8. Legacy signup/request-code also does NOT leak 409 email_exists.
    with patch("app.customer_auth.send_otp_email", side_effect=fake_send):
        r_leg = c2.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Kiran",
                "email": "kiran@example.com",
                "phone": "+919876543210",
                "birthday": "1996-05-15",
                "terms_accepted": True,
            },
        )
    assert r_leg.status_code == 200 and r_leg.get_json()["status"] == "code_sent"


def test_public_salon_skips_qr_png_unless_requested(client, make_salon):
    salon, _ = make_salon(name="Fast Salon")
    default_resp = client.get(f"/api/salons/{salon.id}/public")
    assert default_resp.status_code == 200
    assert default_resp.get_json()["join_qr_data_url"] is None

    qr_resp = client.get(f"/api/salons/{salon.id}/public?include_qr=1")
    assert qr_resp.status_code == 200
    assert str(qr_resp.get_json()["join_qr_data_url"]).startswith("data:image/png;base64,")


def test_db_uniqueness_one_card_per_account_per_salon(app, make_salon, customer_headers):
    salon, _ = make_salon(name="Unique Card Salon")
    _, cust = customer_headers(salon.id, email="unique@card.test")
    with app.app_context():
        dup = Customer(
            salon_id=salon.id,
            account_id=__import__("uuid").UUID(cust["account_id"]),
            member_code="UNIQ-DUP-9999",
            display_name="Duplicate",
            member_token_hash="f" * 64,
        )
        db.session.add(dup)
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_parallel_scans_give_exactly_one_stamp(app, make_salon, customer_headers):
    salon, _ = make_salon(name="Parallel Salon", cooldown_hours=20, latitude=17.44, longitude=78.39)
    c_h, cust = customer_headers(salon.id, email="race@example.com")
    with app.app_context():
        _, tok = ensure_daily_qr(salon)

    if not os.environ.get("POSTGRES_TEST_URL"):
        # On SQLite in-memory (single thread-safe connection), prove back-to-back calls with distinct keys yield 1 stamp.
        c = app.test_client()
        results = [
            c.post(
                "/api/customer/scan",
                headers={**c_h, "Idempotency-Key": f"k-{i}"},
                json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 17.44, "longitude": 78.39},
            )
            for i in range(5)
        ]
        assert all(r.status_code == 200 for r in results)
        with app.app_context():
            assert Visit.query.filter_by(salon_id=salon.id, status="stamped").count() == 1
            assert StampLedger.query.filter_by(salon_id=salon.id, entry_type="visit_stamp").count() == 1
        return

    def worker(i):
        cli = app.test_client()
        return cli.post(
            "/api/customer/scan",
            headers={**c_h, "Idempotency-Key": f"par-{i}"},
            json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 17.44, "longitude": 78.39},
        ).status_code

    with ThreadPoolExecutor(max_workers=5) as ex:
        codes = list(ex.map(worker, range(5)))
    assert all(code in (200, 409) for code in codes)
    with app.app_context():
        assert Visit.query.filter_by(salon_id=salon.id, status="stamped").count() == 1
        assert StampLedger.query.filter_by(salon_id=salon.id, entry_type="visit_stamp").count() == 1


def test_unregistered_gmail_via_login_creates_account_without_salon(app):
    c = app.test_client()
    sent_codes = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (sent_codes.append(kw["code"]), True)[1]):
        r1 = c.post("/api/customer/auth/start/request-code", json={"email": "brandnew@gmail.com"})
    assert r1.status_code == 200 and r1.get_json()["status"] == "code_sent"

    r2 = c.post(
        "/api/customer/auth/start/verify-code",
        json={"email": "brandnew@gmail.com", "code": sent_codes[0]},
    )
    assert r2.status_code == 200
    assert r2.get_json()["status"] == "new"

    r3 = c.post(
        "/api/customer/auth/start/complete",
        json={
            "onboarding_token": r2.get_json()["onboarding_token"],
            "name": "Fresh Member",
            "phone": "+919876543222",
            "birthday": "1997-02-14",
            "terms_accepted": True,
        },
    )
    assert r3.status_code == 201, r3.get_json()
    body = r3.get_json()
    assert body["account_id"] and body["customer"] is None
    h = {"Authorization": f"Bearer {body['access_token']}"}
    assert c.get("/api/customer/my-salons", headers=h).get_json()["salons"] == []
