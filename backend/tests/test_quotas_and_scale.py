"""Tests for per-salon email & SMS quotas, owner lockout (host-only quota edits), OTP reservation, and host pagination."""
import uuid
from datetime import datetime, timezone

from app.extensions import db
from app.models import CustomerProfile, HostAdmin, HostAdminAuditLog, HostAdminSession, Message, SmsQuotaUsage
from app.security import hash_password, token_hash
from app.sms import get_sms_quota_snapshot, reserve_sms_quota
from app.tasks import _flush_queued_messages


def _create_host_cookies(app, client, email="host@example.com", password="HostPassword123!"):
    from datetime import timedelta
    import jwt
    from app.models import utcnow
    from app.security import new_token

    now = utcnow()
    host = HostAdmin(
        id="host",
        email=email,
        password_hash=hash_password(password),
        totp_enabled_at=now,
        created_at=now,
        updated_at=now,
    )
    sid = uuid.uuid4()
    jti = new_token(16)
    rt = new_token(24)
    csrf = new_token(16)
    sess = HostAdminSession(
        id=sid,
        jti=jti,
        refresh_hash=token_hash(rt),
        expires_at=now + timedelta(hours=2),
        created_at=now,
    )
    db.session.add_all([host, sess])
    db.session.commit()

    access_jwt = jwt.encode(
        {
            "sub": "host",
            "email": email,
            "sid": str(sid),
            "jti": jti,
            "iss": app.config["JWT_ISSUER"],
            "aud": app.config["HOST_ADMIN_JWT_AUDIENCE"],
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
            "typ": "host_access",
        },
        app.config["JWT_SECRET_KEY"],
        algorithm="HS256",
    )
    client.set_cookie("lfh_access", access_jwt)
    client.set_cookie("lfh_csrf", csrf)
    return {"X-CSRF-Token": csrf}


def test_owner_cannot_modify_own_email_or_sms_quota(app, client, make_salon, make_staff, bearer_headers):
    salon, _ = make_salon(name="Quota Salon")
    make_staff("owner@quota.test", role="owner", salon=salon)
    h = bearer_headers("owner@quota.test")

    # Defaults present and read-only
    st = client.get(f"/api/salons/{salon.id}/settings", headers=h)
    assert st.status_code == 200
    body = st.get_json()
    assert body["salon"]["daily_email_limit"] == 100
    assert body["salon"]["daily_sms_limit"] == 50
    assert body["sms_stats"]["daily_limit"] == 50
    assert body["sms_stats"]["sent_today"] == 0

    # Owner attempting to raise own email or SMS quota -> 403
    r1 = client.patch(f"/api/salons/{salon.id}/settings", headers=h, json={"daily_email_limit": 5000})
    assert r1.status_code == 403
    r2 = client.patch(f"/api/salons/{salon.id}/settings", headers=h, json={"daily_sms_limit": 5000})
    assert r2.status_code == 403

    # Limits remain untouched
    st2 = client.get(f"/api/salons/{salon.id}/settings", headers=h).get_json()
    assert st2["salon"]["daily_email_limit"] == 100
    assert st2["salon"]["daily_sms_limit"] == 50


def test_two_salons_isolated_email_and_sms_quotas_and_otp_headroom(
    app, client, make_salon, make_staff, join_customer
):
    salon_a, _ = make_salon(name="Salon A")
    salon_b, _ = make_salon(name="Salon B")
    salon_a.daily_email_limit = 1
    salon_a.daily_sms_limit = 1
    salon_b.daily_email_limit = 2
    salon_b.daily_sms_limit = 2
    db.session.commit()

    app.config["EMAIL_DAILY_GLOBAL_LIMIT"] = 10
    app.config["EMAIL_OTP_RESERVED_DAILY"] = 2
    app.config["SMS_DAILY_GLOBAL_LIMIT"] = 4
    app.config["SMS_OTP_RESERVED_DAILY"] = 1

    # Opt in 2 customers in Salon A and 1 in Salon B (with phones)
    a1 = join_customer(salon_a.id, name="A1", email="a1@t.local", phone="+919876543211", marketing_ok=True, sms_ok=True)
    a2 = join_customer(salon_a.id, name="A2", email="a2@t.local", phone="+919876543212", marketing_ok=True, sms_ok=True)
    b1 = join_customer(salon_b.id, name="B1", email="b1@t.local", phone="+919876543213", marketing_ok=True, sms_ok=True)
    for row, ph in ((a1, "+919876543211"), (a2, "+919876543212"), (b1, "+919876543213")):
        prof = db.session.get(CustomerProfile, uuid.UUID(row["customer_id"]))
        prof.marketing_ok = True
        prof.sms_ok = True
        prof.phone = ph
    db.session.commit()

    ref_now = datetime.now(timezone.utc)
    for idx, (sal, cust) in enumerate(((salon_a, a1), (salon_a, a2), (salon_b, b1))):
        cid = uuid.UUID(cust["customer_id"])
        db.session.add(
            Message(
                salon_id=sal.id,
                customer_id=cid,
                kind="salon_update",
                channel="email",
                priority="marketing",
                key=f"em-{idx}",
                subject="Hi",
                text="Body",
                status="queued",
            )
        )
        db.session.add(
            Message(
                salon_id=sal.id,
                customer_id=cid,
                kind="salon_update",
                channel="sms",
                priority="marketing",
                key=f"sm-{idx}",
                subject="Hi",
                text="SMS Body",
                status="queued",
            )
        )
    db.session.commit()

    sent_emails = []
    sent_sms = []
    res = _flush_queued_messages(
        ref_now=ref_now,
        sender=lambda **kw: sent_emails.append(kw["to"]) or True,
        sms_sender=lambda **kw: sent_sms.append(kw["to"]) or True,
    )
    # Promotional email rows are strictly suppressed (codes-only policy);
    # Salon A SMS capped at 1 (a2 deferred) while Salon B still sends its own 1 SMS!
    assert sent_emails == []
    assert "+919876543211" in sent_sms
    assert "+919876543212" not in sent_sms
    assert "+919876543213" in sent_sms
    assert res["deferred"] == 1
    assert res["suppressed"] == 3

    # Global SMS marketing cap = 4 - 1 = 3. 2 already sent, 1 marketing left, OTP headroom preserved.
    ok_mkt1, _ = reserve_sms_quota("marketing", app.config, now_utc=ref_now)
    ok_mkt2, reason = reserve_sms_quota("marketing", app.config, now_utc=ref_now)
    ok_otp, _ = reserve_sms_quota("transactional", app.config, now_utc=ref_now)
    assert ok_mkt1 is True
    assert ok_mkt2 is False and reason == "sms_marketing_quota_reserved_for_otp"
    assert ok_otp is True
    snap = get_sms_quota_snapshot(app.config, now_utc=ref_now)
    assert snap["marketing_remaining"] == 0 and snap["transactional_remaining"] == 0
    assert db.session.get(SmsQuotaUsage, ref_now.date()) is not None


def test_host_admin_quota_edit_and_pagination(app, client, make_salon):
    salons = [make_salon(name=f"Salon {i:02d}")[0] for i in range(4)]
    csrf_h = _create_host_cookies(app, client)

    # Pagination returns exact slices and totals
    p1 = client.get("/api/host-admin/salons?page=1&page_size=2")
    assert p1.status_code == 200
    d1 = p1.get_json()
    assert len(d1["items"]) == 2
    assert d1["pagination"] == {"page": 1, "page_size": 2, "total": 4, "total_pages": 2}

    p2 = client.get("/api/host-admin/salons?page=2&page_size=2").get_json()
    assert len(p2["items"]) == 2
    assert {x["id"] for x in d1["items"]}.isdisjoint({x["id"] for x in p2["items"]})

    # Host Admin updates Salon 0 quotas (including setting SMS=0 to pause)
    target = salons[0]
    upd = client.patch(
        f"/api/host-admin/salons/{target.id}/quotas",
        headers=csrf_h,
        json={"daily_email_limit": 250, "daily_sms_limit": 0},
    )
    assert upd.status_code == 200
    assert upd.get_json() == {"ok": True, "daily_email_limit": 250, "daily_sms_limit": 0}

    detail = client.get(f"/api/host-admin/salons/{target.id}").get_json()
    assert detail["quotas"]["daily_email_limit"] == 250
    assert detail["quotas"]["daily_sms_limit"] == 0
    assert HostAdminAuditLog.query.filter_by(action="salon.quotas_updated", target_salon_id=target.id).count() == 1
