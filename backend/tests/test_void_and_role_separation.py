"""Tests for owner stamp voiding (reversing rewards, badges & referrals) and strict role/cookie isolation."""
import uuid
from datetime import datetime, timedelta, timezone
from app.extensions import db
from app.loyalty_service import scan_to_stamp_atomic
from app.models import AuditLog, Customer, CustomerBadge, ReferralAward, Reward, Visit
from app.qr_service import ensure_daily_qr


def test_void_stamp_reverses_reward_badges_referral_and_logs_audit(
    app, client, make_salon, make_staff, bearer_headers, customer_headers
):
    salon, _ = make_salon(cooldown_hours=0, stamps_required=8, referral_bonus_stamps=1)
    make_staff("owner@void.test", role="owner", salon=salon)
    make_staff("staff@void.test", role="staff", salon=salon)
    owner_h = bearer_headers("owner@void.test")
    staff_h = bearer_headers("staff@void.test")

    alice_h, alice = customer_headers(salon.id, name="Alice", email="alice@void.test")
    alice_id = uuid.UUID(alice["id"])
    alice_row = db.session.get(Customer, alice_id)
    base_t = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)

    last_visit_id = None
    last_reward_id = None
    for step in range(1, 9):
        t = base_t + timedelta(hours=step * 2)
        _, tok = ensure_daily_qr(salon, now_utc=t)
        res, _ = scan_to_stamp_atomic(
            salon=salon, customer=alice_row, qr_token=tok, latitude=12.9716, longitude=77.5946, now_utc=t
        )
        last_visit_id = res["visit_id"]
        if step == 8:
            last_reward_id = res["reward_id"]

    assert {b.badge for b in CustomerBadge.query.filter_by(customer_id=alice_id).all()} == {"Bronze", "Silver", "Gold"}
    assert db.session.get(Reward, uuid.UUID(last_reward_id)).status == "available"

    # Staff cannot void (owner/platform_admin only)
    assert client.post(
        f"/api/salons/{salon.id}/checkins/{last_visit_id}/void",
        headers=staff_h,
        json={"reason": "Should fail"},
    ).status_code == 403

    # Owner must provide a reason
    assert client.post(
        f"/api/salons/{salon.id}/checkins/{last_visit_id}/void",
        headers=owner_h,
        json={"reason": ""},
    ).status_code == 400

    # Owner voids visit #8 -> reverses reward, restores balance to 7, revokes Gold badge, writes audit log!
    v_res = client.post(
        f"/api/salons/{salon.id}/checkins/{last_visit_id}/void",
        headers=owner_h,
        json={"reason": "Duplicate scan error"},
    )
    assert v_res.status_code == 200, v_res.get_json()
    vd = v_res.get_json()
    assert vd["status"] == "voided"
    assert vd["stamps_balance"] == 7
    assert vd["lifetime_stamps"] == 7
    assert vd["loyalty_badge"] == "Silver"
    assert "Gold" in vd["revoked_badges"]
    assert len(vd["voided_rewards"]) == 1
    assert db.session.get(Reward, uuid.UUID(last_reward_id)).status == "voided"
    assert {b.badge for b in CustomerBadge.query.filter_by(customer_id=alice_id).all()} == {"Bronze", "Silver"}
    assert AuditLog.query.filter_by(event_type="visit.voided").count() == 1
    assert AuditLog.query.filter_by(event_type="badge.revoked").count() == 1

    # Bob uses Alice's referral code -> his first scan awards Alice +1 (restoring Gold + unlocking reward)
    alice_card = client.get("/api/customer/card", headers=alice_h).get_json()
    _, bob = customer_headers(salon.id, name="Bob", email="bob@void.test", ref=alice_card["referral_code"])
    bob_row = db.session.get(Customer, uuid.UUID(bob["id"]))
    t_bob = base_t + timedelta(hours=24)
    _, b_tok = ensure_daily_qr(salon, now_utc=t_bob)
    b_res, _ = scan_to_stamp_atomic(
        salon=salon, customer=bob_row, qr_token=b_tok, latitude=12.9716, longitude=77.5946, now_utc=t_bob
    )
    assert b_res["referral_bonus_awarded"] is True
    assert ReferralAward.query.count() == 1

    # Voiding Bob's first visit reverses Bob's stamp AND Alice's referral bonus, reward, and Gold badge!
    b_void = client.post(
        f"/api/salons/{salon.id}/checkins/{b_res['visit_id']}/void",
        headers=owner_h,
        json={"reason": "Invalid visit"},
    )
    assert b_void.status_code == 200 and b_void.get_json()["referral_reversed"] is True
    assert ReferralAward.query.filter_by(status="awarded").count() == 0
    assert ReferralAward.query.one().status == "reversed"
    assert AuditLog.query.filter_by(event_type="referral.bonus_reversed").count() == 1
    db.session.refresh(alice_row)
    assert alice_row.lifetime_stamps == 7 and alice_row.stamps_balance == 7
    assert {b.badge for b in CustomerBadge.query.filter_by(customer_id=alice_id).all()} == {"Bronze", "Silver"}

    # Live check-in feed exposes voided visits clearly
    feed = client.get(f"/api/salons/{salon.id}/checkins", headers=owner_h).get_json()["items"]
    assert any(item["visit_id"] == last_visit_id and item["status"] == "voided" for item in feed)


def test_strict_role_and_tenant_separation(app, client, make_salon, make_staff, bearer_headers, customer_headers):
    s1, _ = make_salon(name="Salon Alpha")
    s2, _ = make_salon(name="Salon Beta")
    make_staff("owner1@sep.test", role="owner", salon=s1)
    make_staff("owner2@sep.test", role="owner", salon=s2)
    owner1_h = bearer_headers("owner1@sep.test")
    owner2_h = bearer_headers("owner2@sep.test")
    cust1_h, _ = customer_headers(s1.id, email="c1@sep.test")

    # Customer cannot access ANY owner/staff endpoints
    for path in (
        f"/api/salons/{s1.id}/overview",
        f"/api/salons/{s1.id}/checkins",
        f"/api/salons/{s1.id}/customers",
        f"/api/salons/{s1.id}/settings",
        f"/api/salons/{s1.id}/audit-logs",
        "/api/auth/me",
    ):
        assert client.get(path, headers=cust1_h).status_code in (401, 403), path

    # Owner cannot access customer self-service endpoints
    for path in ("/api/customer/card", "/api/customer/badges", "/api/customer/rewards", "/api/customer/history", "/api/customer/auth/me"):
        assert client.get(path, headers=owner1_h).status_code == 401, path

    # Customer from Salon Alpha cannot stamp Salon Beta's QR without joining Salon Beta first
    _, tok_s2 = ensure_daily_qr(s2)
    cross_scan = client.post(
        "/api/customer/scan",
        headers=cust1_h,
        json={"salon_id": str(s2.id), "qr_token": tok_s2, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert cross_scan.status_code == 409
    assert cross_scan.get_json()["code"] == "not_joined_salon"
    assert Visit.query.filter_by(salon_id=s2.id).count() == 0

    # Salon Alpha owner cannot see Salon Beta data
    assert client.get(f"/api/salons/{s2.id}/checkins", headers=owner1_h).status_code == 403
    assert client.get(f"/api/salons/{s2.id}/customers", headers=owner1_h).status_code == 403
    assert client.get(f"/api/salons/{s2.id}/settings", headers=owner1_h).status_code == 403
    assert client.get(f"/api/salons/{s1.id}/checkins", headers=owner2_h).status_code == 403
