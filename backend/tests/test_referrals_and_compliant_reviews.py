"""Phase 2 tests: Owner Referral Management + Policy-Compliant Google Reviews."""
import uuid
from unittest.mock import patch

from app.extensions import db
from app.models import AuditLog, Customer, CustomerProfile, ReferralAward, SalonGoogleReviewClick, Visit
from app.qr_service import ensure_daily_qr


def test_owner_referral_management_toggle_disable_regenerate_search_and_reverse(
    app, make_salon, make_staff, bearer_headers, customer_headers
):
    salon_a, _ = make_salon(name="Ref Salon A", latitude=17.4326, longitude=78.4071, geofence_radius_meters=200)
    salon_b, _ = make_salon(name="Ref Salon B", latitude=17.4500, longitude=78.4200, geofence_radius_meters=200)
    make_staff("owner-a@ref.test", role="owner", salon=salon_a)
    make_staff("owner-b@ref.test", role="owner", salon=salon_b)
    ha = bearer_headers("owner-a@ref.test")
    hb = bearer_headers("owner-b@ref.test")

    c = app.test_client()
    # Cross-salon owner CANNOT view or manage Salon A referrals.
    assert c.get(f"/api/salons/{salon_a.id}/referrals", headers=hb).status_code in (401, 403)

    # Create referrer at Salon A and a customer at Salon B.
    alice_h, alice = customer_headers(salon_a.id, name="Alice", email="alice@ref.test")
    _, bob_b = customer_headers(salon_b.id, name="Bob B", email="bobb@ref.test")
    with app.app_context():
        alice_prof = db.session.get(CustomerProfile, uuid.UUID(alice["id"]))
        alice_code = alice_prof.referral_code
        bob_b_code = db.session.get(CustomerProfile, uuid.UUID(bob_b["id"])).referral_code
        _, tok_a = ensure_daily_qr(salon_a)

    # Set bonus stamps = 2 and referrals_enabled = True.
    s_res = c.patch(
        f"/api/salons/{salon_a.id}/referrals/settings",
        headers=ha,
        json={"referrals_enabled": True, "referral_bonus_stamps": 2},
    )
    assert s_res.status_code == 200 and s_res.get_json()["referral_bonus_stamps"] == 2

    # Invalid bonus (>10) rejected.
    assert (
        c.patch(
            f"/api/salons/{salon_a.id}/referrals/settings",
            headers=ha,
            json={"referral_bonus_stamps": 11},
        ).status_code
        == 400
    )

    # Cross-salon referral code (bob_b_code from Salon B) MUST NOT link at Salon A.
    codes = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        r_req = c.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Charu",
                "email": "charu@ref.test",
                "phone": "9876543210",
                "birthday": "1996-03-04",
                "terms_accepted": True,
                "ref": bob_b_code,
            },
        )
        assert r_req.status_code == 200
        r_ver = c.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_a.id), "email": "charu@ref.test", "purpose": "signup", "code": codes[-1]},
        )
        assert r_ver.status_code == 201
        charu_id = r_ver.get_json()["customer"]["id"]
    with app.app_context():
        assert db.session.get(CustomerProfile, uuid.UUID(charu_id)).referred_by is None

    # Disable Alice's code -> customer card hides referral_url and new signup cannot use it.
    tog = c.post(
        f"/api/salons/{salon_a.id}/referrals/codes/{alice['id']}/toggle",
        headers=ha,
        json={"disabled": True},
    )
    assert tog.status_code == 200 and tog.get_json()["disabled"] is True
    assert c.get("/api/customer/card", headers=alice_h).get_json()["referral_url"] is None

    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        c.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Dev Disabled",
                "email": "devd@ref.test",
                "phone": "9876543211",
                "birthday": "1995-05-05",
                "terms_accepted": True,
                "ref": alice_code,
            },
        )
        r_dev = c.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_a.id), "email": "devd@ref.test", "purpose": "signup", "code": codes[-1]},
        )
        dev_id = r_dev.get_json()["customer"]["id"]
    with app.app_context():
        assert db.session.get(CustomerProfile, uuid.UUID(dev_id)).referred_by is None

    # Regenerate Alice's code -> new code active, old code invalid.
    regen = c.post(
        f"/api/salons/{salon_a.id}/referrals/codes/{alice['id']}/regenerate",
        headers=ha,
        json={},
    )
    assert regen.status_code == 200
    new_alice_code = regen.get_json()["referral_code"]
    assert new_alice_code != alice_code

    # Friend joins with new_alice_code -> shows as 'pending' in owner dashboard.
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        c.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Esha",
                "email": "esha@ref.test",
                "phone": "9876543212",
                "birthday": "1997-07-07",
                "terms_accepted": True,
                "ref": new_alice_code,
            },
        )
        r_esha = c.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_a.id), "email": "esha@ref.test", "purpose": "signup", "code": codes[-1]},
        )
        esha_h = {"Authorization": f"Bearer {r_esha.get_json()['access_token']}"}
        esha_id = r_esha.get_json()["customer"]["id"]

    pending = c.get(f"/api/salons/{salon_a.id}/referrals?q={new_alice_code}", headers=ha).get_json()
    assert pending["summary"]["pending"] == 1
    assert len(pending["history"]) == 1 and pending["history"][0]["status"] == "pending"

    # Esha completes first valid visit inside Salon A geofence -> Alice earns +2 bonus stamps!
    sc = c.post(
        "/api/customer/scan",
        headers=esha_h,
        json={"salon_id": str(salon_a.id), "qr_token": tok_a, "latitude": 17.4326, "longitude": 78.4071, "accuracy_meters": 15},
    )
    assert sc.status_code == 200, sc.get_json()
    assert sc.get_json()["referral_bonus_awarded"] is True

    after_award = c.get(f"/api/salons/{salon_a.id}/referrals", headers=ha).get_json()
    assert after_award["summary"]["awarded"] == 1
    assert after_award["summary"]["total_bonus_stamps"] == 2
    award_id = after_award["history"][0]["award_id"]
    with app.app_context():
        assert db.session.get(Customer, uuid.UUID(alice["id"])).stamps_balance == 2

    # Owner reverses the fraudulent referral bonus directly -> Alice debited, Esha's visit KEPT, audit logged!
    rev = c.post(
        f"/api/salons/{salon_a.id}/referrals/awards/{award_id}/reverse",
        headers=ha,
        json={"reason": "Suspected duplicate account"},
    )
    assert rev.status_code == 200, rev.get_json()
    assert rev.get_json()["status"] == "reversed"
    assert rev.get_json()["referrer_stamps_balance"] == 0
    # Second reversal rejected with 409.
    assert (
        c.post(
            f"/api/salons/{salon_a.id}/referrals/awards/{award_id}/reverse",
            headers=ha,
            json={"reason": "Retry reverse"},
        ).status_code
        == 409
    )
    with app.app_context():
        assert db.session.get(Customer, uuid.UUID(alice["id"])).stamps_balance == 0
        # Friend's legitimate visit is still stamped!
        assert Visit.query.filter_by(salon_id=salon_a.id, customer_id=uuid.UUID(esha_id), status="stamped").count() == 1
        assert ReferralAward.query.filter_by(id=uuid.UUID(award_id)).one().status == "reversed"
        assert AuditLog.query.filter_by(salon_id=salon_a.id, event_type="referral.bonus_reversed").count() == 1

    # Turn referrals off completely -> card hides referral_url.
    off = c.patch(
        f"/api/salons/{salon_a.id}/referrals/settings",
        headers=ha,
        json={"referrals_enabled": False},
    )
    assert off.status_code == 200 and off.get_json()["referrals_enabled"] is False
    assert c.get("/api/customer/card", headers=alice_h).get_json()["referral_url"] is None


def test_google_reviews_are_non_incentivized_and_record_clicks_only(
    app, make_salon, make_staff, bearer_headers, customer_headers
):
    import sqlalchemy as sa

    salon, _ = make_salon(name="Review Salon", latitude=17.4326, longitude=78.4071, geofence_radius_meters=200)
    make_staff("rev-owner@x.test", role="owner", salon=salon)
    with app.app_context():
        try:
            db.session.execute(sa.text("ALTER TABLE salons ADD COLUMN google_review_url VARCHAR(500)"))
            db.session.commit()
        except Exception:
            db.session.rollback()
    h = bearer_headers("rev-owner@x.test")
    c = app.test_client()

    # Reject non-Google or http:// URLs.
    assert (
        c.patch(
            f"/api/salons/{salon.id}/settings",
            headers=h,
            json={"google_review_url": "https://evil.example.com/review"},
        ).status_code
        == 400
    )
    assert (
        c.patch(
            f"/api/salons/{salon.id}/settings",
            headers=h,
            json={"google_review_url": "http://g.page/r/test/review"},
        ).status_code
        == 400
    )
    ok_save = c.patch(
        f"/api/salons/{salon.id}/settings",
        headers=h,
        json={"google_review_url": "https://g.page/r/CUtestSalon123/review"},
    )
    assert ok_save.status_code == 200

    cust_h, cust = customer_headers(salon.id, name="Meera", email="meera@rev.test")
    with app.app_context():
        _, tok = ensure_daily_qr(salon)

    # Every visit response includes the official review URL (no badge gating).
    sc = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": tok, "latitude": 17.4326, "longitude": 78.4071, "accuracy_meters": 10},
    )
    assert sc.status_code == 200
    assert sc.get_json()["google_review_url"] == "https://g.page/r/CUtestSalon123/review"
    visit_id = sc.get_json()["visit_id"]

    # Incentivized claim and owner approval endpoints are strictly disabled (410).
    claim = c.post("/api/customer/reviews/claim", headers=cust_h, json={"reviewer_name": "Meera G"})
    assert claim.status_code == 410 and claim.get_json()["code"] == "review_rewards_disabled"
    appr = c.post(f"/api/salons/{salon.id}/reviews/{uuid.uuid4()}/approve", headers=h, json={})
    assert appr.status_code == 410 and appr.get_json()["code"] == "review_rewards_disabled"

    # Button click tracking works and NEVER adds stamps or claims review was posted.
    clk = c.post("/api/customer/reviews/click", headers=cust_h, json={"visit_id": visit_id})
    assert clk.status_code == 201 and clk.get_json()["recorded"] is True
    with app.app_context():
        assert db.session.get(Customer, uuid.UUID(cust["id"])).stamps_balance == 1
        assert SalonGoogleReviewClick.query.filter_by(salon_id=salon.id, customer_id=uuid.UUID(cust["id"])).count() == 1
        assert AuditLog.query.filter_by(salon_id=salon.id, event_type="review.link_clicked").count() == 1

    owner_rev = c.get(f"/api/salons/{salon.id}/reviews", headers=h).get_json()
    assert owner_rev["incentives_enabled"] is False
    assert owner_rev["click_count"] == 1
    assert owner_rev["items"] == []
