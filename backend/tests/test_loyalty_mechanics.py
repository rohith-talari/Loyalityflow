"""Tests for 30-day reward expiry, redemption reversal/void, and card reissue."""
import uuid
from datetime import datetime, timedelta, timezone
from app.extensions import db
from app.loyalty_service import scan_to_stamp_atomic
from app.models import AuditLog, Customer, MemberTokenHistory, Reward
from app.qr_service import ensure_daily_qr


def test_8_stamps_reward_30_day_expiry_reversal_and_void(app, client, make_salon, make_staff, bearer_headers, customer_headers):
    salon, _ = make_salon(stamps_required=8, cooldown_hours=0, reward_validity_days=30)
    make_staff("owner@rew.test", role="owner", salon=salon)
    headers = bearer_headers("owner@rew.test")
    _, cust = customer_headers(salon.id, email="rew@example.com")
    cust_row = db.session.get(Customer, uuid.UUID(cust["id"]))
    base_t = datetime.now(timezone.utc) - timedelta(days=2)

    d8 = None
    for i in range(8):
        t = base_t + timedelta(hours=i * 2)
        _, tok = ensure_daily_qr(salon, now_utc=t)
        d8, status = scan_to_stamp_atomic(
            salon=salon, customer=cust_row, qr_token=tok, latitude=12.9716, longitude=77.5946, now_utc=t
        )
        assert status == 200
        if i < 7:
            assert d8["reward_unlocked"] is False
    assert d8["reward_unlocked"] is True and d8["stamps"] == 0
    reward_id = d8["reward_id"]

    reward = db.session.get(Reward, uuid.UUID(reward_id))
    assert 29 <= (reward.expires_at - reward.created_at).days <= 30

    red = client.post(
        f"/api/salons/{salon.id}/rewards/redeem-by-code",
        headers={**headers, "Idempotency-Key": "redeem-1"},
        json={"redemption_code": d8["reward_code"]},
    )
    assert red.status_code == 200 and red.get_json()["status"] == "redeemed"

    rev = client.post(
        f"/api/salons/{salon.id}/rewards/{reward_id}/void",
        headers={**headers, "Idempotency-Key": "rev-1"},
        json={"reason": "Scanned wrong card", "restore": True},
    )
    assert rev.status_code == 200 and rev.get_json()["status"] == "available"

    reward.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.session.commit()
    assert client.post(f"/api/salons/{salon.id}/rewards/{reward_id}/redeem", headers=headers, json={}).status_code == 409

    assert client.post(f"/api/salons/{salon.id}/rewards/{reward_id}/void", headers=headers, json={"reason": ""}).status_code == 400
    voided = client.post(
        f"/api/salons/{salon.id}/rewards/{reward_id}/void",
        headers=headers,
        json={"reason": "Expired promo cancelled"},
    )
    assert voided.status_code == 200 and voided.get_json()["status"] == "voided"
    assert AuditLog.query.filter_by(event_type="reward.reversed").count() == 1
    assert AuditLog.query.filter_by(event_type="reward.voided").count() == 1


def test_card_reissue_invalidates_old_token_and_preserves_history(app, client, make_salon, join_customer):
    salon, _ = make_salon(cooldown_hours=0)
    member = join_customer(salon.id)
    old_token = member["token"]
    cust_row = db.session.get(Customer, uuid.UUID(member["customer_id"]))
    base_t = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    for i in range(2):
        t = base_t + timedelta(hours=i * 2)
        _, qr_tok = ensure_daily_qr(salon, now_utc=t)
        scan_to_stamp_atomic(
            salon=salon, customer=cust_row, qr_token=qr_tok, latitude=12.9716, longitude=77.5946, now_utc=t
        )

    reissued = client.post("/api/card/reissue", json={"token": old_token, "reason": "shared screenshot"})
    assert reissued.status_code == 200
    new_token = reissued.get_json()["token"]
    assert new_token != old_token and reissued.get_json()["stamps_preserved"] == 2
    assert client.post("/api/card", json={"token": old_token}).status_code == 404

    card = client.post("/api/card", json={"token": new_token}).get_json()
    assert card["stamps"] == 2 and len(card["history"]) == 2
    assert MemberTokenHistory.query.count() == 1
    audit = AuditLog.query.filter_by(event_type="card.reissued").one()
    assert old_token not in str(audit.metadata_json) and new_token not in str(audit.metadata_json)
