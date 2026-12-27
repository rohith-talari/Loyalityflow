"""PostgreSQL Row-Level Security (RLS) enforcement tests (no app.mode bypass, NOBYPASSRLS role)."""
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import fakeredis
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from app import create_app
from app.db_rls import account_context, tenant_context, verify_rls_db_role
from app.extensions import db
from app.models import Customer, CustomerAccount, SalonService, SalonUpdate, utcnow
from app.tasks import cleanup_idempotency_keys, expire_rewards, rotate_daily_qrs, send_campaigns

IS_PG = os.environ.get("TEST_DATABASE_URL", "").startswith("postgres")
APP_DB_URL = os.environ.get("TEST_APP_DATABASE_URL", "")


@pytest.mark.skipif(not IS_PG, reason="PostgreSQL RLS catalog test requires TEST_DATABASE_URL")
def test_every_table_with_salon_id_has_forced_rls(app):
    """Fail if ANY table with a salon_id column lacks ENABLE + FORCE ROW LEVEL SECURITY or a policy."""
    tables_with_salon_id = [
        r[0]
        for r in db.session.execute(
            text(
                """
                SELECT DISTINCT table_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND column_name = 'salon_id'
                ORDER BY table_name
                """
            )
        ).all()
    ]
    assert len(tables_with_salon_id) >= 20

    # Also include the tenant root table itself.
    required = sorted(set(tables_with_salon_id) | {"salons"})
    missing = []
    app_mode_refs = []
    for tbl in required:
        flags = db.session.execute(
            text(
                """
                SELECT c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = :tbl
                """
            ),
            {"tbl": tbl},
        ).first()
        policies = db.session.execute(
            text(
                """
                SELECT policyname, COALESCE(qual, ''), COALESCE(with_check, '')
                FROM pg_policies
                WHERE schemaname = 'public' AND tablename = :tbl
                """
            ),
            {"tbl": tbl},
        ).all()
        if not flags or not flags[0] or not flags[1] or not policies:
            missing.append((tbl, flags, len(policies)))
        for pol_name, qual, wc in policies:
            if "app.mode" in qual.lower() or "app.mode" in wc.lower():
                app_mode_refs.append((tbl, pol_name, qual, wc))

    assert not missing, f"Tables missing ENABLE/FORCE RLS or policies: {missing}"
    assert not app_mode_refs, f"Forbidden app.mode reference found in RLS policy: {app_mode_refs}"


def test_rls_migration_contains_no_passwords():
    path = os.path.join(os.path.dirname(__file__), "..", "migrations", "versions", "0008_postgres_rls.py")
    with open(path, encoding="utf-8") as fh:
        source = fh.read().lower()
    code_lines = [ln for ln in source.splitlines() if not ln.strip().startswith("#") and not ln.strip().startswith("--")]
    code_only = "\n".join(code_lines)
    assert "identified by" not in code_only
    assert "password '" not in code_only
    assert 'password "' not in code_only
    assert "app.mode" not in code_only.split("def upgrade()")[1]


@pytest.mark.skipif(not (IS_PG and APP_DB_URL), reason="Requires TEST_DATABASE_URL and TEST_APP_DATABASE_URL")
def test_startup_refuses_superuser_and_accepts_nobypassrls_role(app):
    # Superuser/migration engine MUST be refused.
    with pytest.raises(RuntimeError, match="must NOT be superuser or have BYPASSRLS"):
        verify_rls_db_role(db.engine)

    # Runtime NOBYPASSRLS role MUST pass.
    app_engine = create_engine(APP_DB_URL)
    try:
        info = verify_rls_db_role(app_engine)
        assert info["rolsuper"] is False
        assert info["rolbypassrls"] is False
        assert info["role"] == "loyalty_app"
    finally:
        app_engine.dispose()


@pytest.mark.skipif(not (IS_PG and APP_DB_URL), reason="Requires TEST_DATABASE_URL and TEST_APP_DATABASE_URL")
def test_cross_salon_sql_isolation_and_no_app_mode_bypass(
    app, make_salon, make_staff, customer_headers
):
    salon_a, _ = make_salon(name="Salon Alpha")
    salon_b, _ = make_salon(name="Salon Beta")
    make_staff("owner-a@rls.test", salon=salon_a)
    make_staff("owner-b@rls.test", salon=salon_b)
    _, cust_a = customer_headers(salon_a.id, name="Alice A", email="alice@rls.test", marketing_ok=True)
    _, cust_b = customer_headers(salon_b.id, name="Bob B", email="bob@rls.test", marketing_ok=True)

    svc_a = SalonService(salon_id=salon_a.id, name="Alpha Cut", category="Haircuts & Styling", price_minor=30000)
    svc_b = SalonService(salon_id=salon_b.id, name="Beta Facial", category="Facials & Cleanup", price_minor=90000)
    upd_a = SalonUpdate(salon_id=salon_a.id, title="Alpha Update", body="Only Alpha")
    upd_b = SalonUpdate(salon_id=salon_b.id, title="Beta Update", body="Only Beta")
    db.session.add_all([svc_a, svc_b, upd_a, upd_b])
    db.session.commit()

    app_engine = create_engine(APP_DB_URL)
    try:
        with app_engine.connect() as conn:
            # 1. No tenant context -> 0 rows everywhere (fail-closed)
            for tbl in ("salons", "customers", "customer_profiles", "customer_badges", "salon_services", "salon_updates"):
                assert conn.execute(text(f"SELECT count(*) FROM {tbl}")).scalar() == 0

            # 2. Attempting to spoof app.mode does NOTHING
            for fake_mode in ("admin", "bypass", "platform_admin", "system", "all"):
                conn.execute(text("SELECT set_config('app.mode', :m, true)"), {"m": fake_mode})
                assert conn.execute(text("SELECT count(*) FROM customers")).scalar() == 0
                assert conn.execute(text("SELECT count(*) FROM salons")).scalar() == 0
            conn.rollback()

        with app_engine.connect() as conn:
            # 3. Scoped to Salon A -> sees ONLY Salon A
            conn.execute(text("SELECT set_config('app.salon_id', :sid, true)"), {"sid": str(salon_a.id)})
            assert [r[0] for r in conn.execute(text("SELECT display_name FROM customers")).all()] == ["Alice A"]
            assert [r[0] for r in conn.execute(text("SELECT name FROM salon_services")).all()] == ["Alpha Cut"]
            assert [r[0] for r in conn.execute(text("SELECT title FROM salon_updates")).all()] == ["Alpha Update"]
            assert conn.execute(
                text("UPDATE customers SET display_name = 'Hacked' WHERE id = :cid"),
                {"cid": uuid.UUID(cust_b["id"])},
            ).rowcount == 0
            conn.rollback()

        with app_engine.connect() as conn:
            # 4. Inserting a Salon B row while scoped to Salon A MUST be rejected by WITH CHECK
            conn.execute(text("SELECT set_config('app.salon_id', :sid, true)"), {"sid": str(salon_a.id)})
            with pytest.raises(DBAPIError):
                conn.execute(
                    text(
                        "INSERT INTO salon_services (id, salon_id, name, category, audience, duration_minutes, price_minor, currency, sort_order, is_active, is_featured) "
                        "VALUES (:id, :sid, 'Injected', 'Add-ons', 'unisex', 15, 1000, 'INR', 0, true, false)"
                    ),
                    {"id": uuid.uuid4(), "sid": salon_b.id},
                )
            conn.rollback()
    finally:
        app_engine.dispose()


@pytest.mark.skipif(not (IS_PG and APP_DB_URL), reason="Requires TEST_DATABASE_URL and TEST_APP_DATABASE_URL")
def test_api_jobs_commit_survival_pool_reset_and_my_salons_under_nobypassrls(app, make_salon, make_staff):
    """End-to-end API, background jobs, commit survival, pool isolation & lf_my_salons() strictly as loyalty_app."""
    salon_a, _ = make_salon(name="Pool Salon A", latitude=12.9716, longitude=77.5946, cooldown_hours=0)
    salon_b, _ = make_salon(name="Pool Salon B", latitude=12.9716, longitude=77.5946, cooldown_hours=0)
    make_staff("owner-a@pool.test", salon=salon_a)
    make_staff("owner-b@pool.test", salon=salon_b)
    make_staff("admin@pool.test", role="platform_admin")

    # Ensure unlinked legacy customer stays excluded from lf_my_salons().
    fake_redis = fakeredis.FakeRedis(decode_responses=True)
    rls_app = create_app(
        {
            "ENV": "testing",
            "TESTING": False,  # Forces real verify_rls_db_role() startup check!
            "SECRET_KEY": "test-secret-key-at-least-32-characters-long!!",
            "JWT_SECRET_KEY": "test-jwt-secret-key-at-least-32-characters-long!!",
            "SQLALCHEMY_DATABASE_URI": APP_DB_URL,
            "COOKIE_SECURE": False,
            "FRONTEND_ORIGINS": ["http://localhost:3000"],
            "PUBLIC_FRONTEND_BASE_URL": "http://localhost:3000",
            "PUBLIC_CUSTOMER_BASE_URL": "http://localhost:3000",
            "PUBLIC_API_BASE_URL": "http://localhost:5000",
            "OPT_OUT_WEBHOOK_SECRET": "test-webhook-secret",
            "ALLOW_PUBLIC_SALON_SIGNUP": True,
            "RATE_LIMIT_ENABLED": True,
        },
        redis_client=fake_redis,
    )
    c = rls_app.test_client()

    # Unknown email failed login (writes salon_id=NULL audit via SECURITY DEFINER)
    bad = c.post("/api/auth/login", json={"email": "nobody@pool.test", "password": "wrongpassword"})
    assert bad.status_code == 401

    # Owner A login + refresh + create service + publish update
    la = c.post("/api/auth/login", json={"email": "owner-a@pool.test", "password": "StrongPassword123!"})
    assert la.status_code == 200, la.get_json()
    a_tok = la.get_json()["access_token"]
    a_ref = la.get_json()["refresh_token"]
    a_h = {"Authorization": f"Bearer {a_tok}"}

    ra = c.post("/api/auth/refresh", json={"refresh_token": a_ref})
    assert ra.status_code == 200, ra.get_json()
    a_h = {"Authorization": f"Bearer {ra.get_json()['access_token']}"}

    # Owner A cannot touch Salon B
    assert c.get(f"/api/salons/{salon_b.id}/customers", headers=a_h).status_code == 403
    assert c.get(f"/api/salons/{salon_b.id}/services", headers=a_h).status_code == 403
    assert c.post(f"/api/salons/{salon_a.id}/services/preset", headers=a_h).status_code == 200

    # Platform admin login, refresh, list salons
    adm = c.post("/api/auth/login", json={"email": "admin@pool.test", "password": "StrongPassword123!"})
    assert adm.status_code == 200, adm.get_json()
    adm_h = {"Authorization": f"Bearer {adm.get_json()['access_token']}"}
    adm_ref = c.post("/api/auth/refresh", json={"refresh_token": adm.get_json()["refresh_token"]})
    assert adm_ref.status_code == 200, adm_ref.get_json()
    adm_h = {"Authorization": f"Bearer {adm_ref.get_json()['access_token']}"}
    listed = c.get("/api/admin/salons", headers=adm_h)
    assert listed.status_code == 200 and len(listed.get_json()["items"]) == 2

    # Display QR requires auth or kiosk link; fresh unauthenticated client gets 401
    anon = rls_app.test_client()
    assert anon.get(f"/api/salons/{salon_a.id}/display-qr").status_code == 401
    lb = c.post("/api/auth/login", json={"email": "owner-b@pool.test", "password": "StrongPassword123!"})
    assert lb.status_code == 200
    b_h = {"Authorization": f"Bearer {lb.get_json()['access_token']}"}
    qr_a = c.get("/api/owner/display-qr", headers=a_h)
    assert qr_a.status_code == 200 and qr_a.get_json()["salon_id"] == str(salon_a.id)
    tok_a = qr_a.get_json()["scan_url"].split("token=")[1]
    qr_b = c.get("/api/owner/display-qr", headers=b_h)
    assert qr_b.status_code == 200 and qr_b.get_json()["salon_id"] == str(salon_b.id)
    tok_b = qr_b.get_json()["scan_url"].split("token=")[1]

    # Kiosk link works via SECURITY DEFINER hash lookup as loyalty_app (no login cookie)
    k_gen = c.post("/api/owner/kiosk-link", headers=a_h, json={})
    assert k_gen.status_code == 201
    k_tok = k_gen.get_json()["kiosk_path"].split("kiosk=")[1]
    k_qr = anon.get(f"/api/kiosk/display-qr?kiosk={k_tok}")
    assert k_qr.status_code == 200 and k_qr.get_json()["salon_id"] == str(salon_a.id)
    assert anon.get(f"/api/salons/{salon_b.id}/display-qr?kiosk={k_tok}").status_code == 403

    codes = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        assert c.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Maya",
                "email": "maya@pool.test",
                "phone": "+919876543212",
                "birthday": "1997-08-20",
                "marketing_ok": True,
                "terms_accepted": True,
            },
        ).status_code == 200
        vr = c.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_a.id), "email": "maya@pool.test", "code": codes[0], "purpose": "signup"},
        )
    assert vr.status_code == 201, vr.get_json()
    maya_h = {"Authorization": f"Bearer {vr.get_json()['access_token']}"}
    maya_id = uuid.UUID(vr.get_json()["customer"]["id"])

    # Scan at Salon A succeeds; cross-salon scan at Salon B rejected with 403
    s_ok = c.post(
        "/api/customer/scan",
        headers=maya_h,
        json={"salon_id": str(salon_a.id), "qr_token": tok_a, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert s_ok.status_code == 200 and s_ok.get_json()["stamps"] == 1
    s_bad = c.post(
        "/api/customer/scan",
        headers=maya_h,
        json={"salon_id": str(salon_b.id), "qr_token": tok_b, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert s_bad.status_code == 403

    # Commit survival + pool non-leakage + lf_my_salons() bound to app.account_id
    with rls_app.app_context():
        with tenant_context(salon_a.id):
            assert Customer.query.count() == 1
            db.session.commit()
            # Must survive commit automatically via after_begin!
            assert Customer.query.count() == 1
        # Outside tenant context -> MUST see 0 rows (no pool leak)
        db.session.commit()
        assert Customer.query.count() == 0

        # Background jobs run cleanly as loyalty_app
        assert rotate_daily_qrs()["ensured"] == 2
        assert expire_rewards()["expired"] == 0
        assert cleanup_idempotency_keys()["deleted"] >= 0
        assert send_campaigns(sender=lambda **kw: True, sms_sender=lambda **kw: True)["failed"] == 0

        # OTP signup already created & linked Maya's unified CustomerAccount; verify lf_my_salons() scoping!
        acct = CustomerAccount.query.filter_by(email="maya@pool.test").one()
        with account_context(acct.id):
            mine = db.session.execute(text("SELECT salon_id FROM lf_my_salons()")).all()
            assert [r[0] for r in mine] == [salon_a.id]
        # Outside account_context -> returns 0 rows (never leaks across accounts)
        assert db.session.execute(text("SELECT * FROM lf_my_salons()")).all() == []

        # Signed STOP webhook without salon_id finds & opts out via lf_find_salons_for_opt_out
        raw_body = json.dumps({"email": "maya@pool.test", "body": "STOP"}).encode()
        sig = hmac.new(b"test-webhook-secret", raw_body, hashlib.sha256).hexdigest()
        wh = c.post(
            "/api/webhooks/opt-out",
            data=raw_body,
            content_type="application/json",
            headers={"X-LoyaltyFlow-Signature": sig},
        )
        assert wh.status_code == 200 and wh.get_json()["matched_profiles"] == 1

        db.session.remove()
        db.engine.dispose()
