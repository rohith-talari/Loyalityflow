"""Tests for JWT HttpOnly cookies, refresh rotation/reuse detection, CSRF, RBAC, rate limits, and audit immutability."""
import pytest
from werkzeug.security import generate_password_hash
from app.extensions import db
from app.models import AuditLog, ConsentRecord, ImmutableRecordError, RefreshToken, Staff, StaffCredential, StampLedger


def test_cookie_auth_csrf_refresh_rotation_and_reuse_detection(app, client, make_salon, make_staff):
    salon, _ = make_salon()
    make_staff("owner@auth.test", password="OwnerPassword123!", role="owner", salon=salon)

    # Login sets HttpOnly cookies
    res = client.post("/api/auth/login", json={"email": "owner@auth.test", "password": "OwnerPassword123!"})
    assert res.status_code == 200
    body = res.get_json()
    csrf = body["csrf_token"]
    old_refresh = body["refresh_token"]

    # Cookie-authenticated state change WITHOUT CSRF header is rejected (403)
    no_csrf = client.patch(f"/api/salons/{salon.id}/settings", json={"cooldown_hours": 12})
    assert no_csrf.status_code == 403
    assert "CSRF" in no_csrf.get_json()["error"]

    # With matching X-CSRF-Token header -> succeeds (200)
    with_csrf = client.patch(
        f"/api/salons/{salon.id}/settings",
        headers={"X-CSRF-Token": csrf},
        json={"cooldown_hours": 12},
    )
    assert with_csrf.status_code == 200

    # Rotate refresh token
    ref1 = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
    assert ref1.status_code == 200
    new_refresh = ref1.get_json()["refresh_token"]
    assert new_refresh != old_refresh

    # Replay the OLD rotated refresh token -> triggers family revocation & auth.refresh.reused audit!
    reused = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
    assert reused.status_code == 401
    assert AuditLog.query.filter_by(event_type="auth.refresh.reused").count() == 1

    # Even the NEW refresh token in that compromised family is now revoked!
    after_revoke = client.post("/api/auth/refresh", json={"refresh_token": new_refresh})
    assert after_revoke.status_code == 401


def test_multitenant_rbac_and_platform_admin_provisioning(app, client, make_salon, make_staff, bearer_headers):
    s1, _ = make_salon(name="Salon One")
    s2, _ = make_salon(name="Salon Two")
    make_staff("owner1@test.local", role="owner", salon=s1)
    staff1 = make_staff("staff1@test.local", role="staff", salon=s1)
    make_staff("admin@test.local", role="platform_admin", salon=None)

    h_owner1 = bearer_headers("owner1@test.local")
    h_staff1 = bearer_headers("staff1@test.local")
    h_admin = bearer_headers("admin@test.local")

    # Cross-tenant isolation: Salon 1 owner cannot touch Salon 2
    assert client.get(f"/api/salons/{s2.id}/overview", headers=h_owner1).status_code == 403
    assert client.get(f"/api/salons/{s2.id}/settings", headers=h_owner1).status_code == 403

    # Role hierarchy: staff cannot read/write settings
    assert client.get(f"/api/salons/{s1.id}/settings", headers=h_staff1).status_code == 403
    assert client.patch(f"/api/salons/{s1.id}/settings", headers=h_staff1, json={"cooldown_hours": 1}).status_code == 403

    # Non-admin cannot access platform admin salon provisioning
    assert client.post("/api/admin/salons", headers=h_owner1, json={"name": "Rogue"}).status_code == 403

    # Platform admin provisions a new salon with owner
    created = client.post(
        "/api/admin/salons",
        headers=h_admin,
        json={
            "name": "Salon Three",
            "timezone": "America/New_York",
            "owner_email": "owner3@test.local",
            "owner_password": "OwnerThreePass123!",
        },
    )
    assert created.status_code == 201
    s3_id = created.get_json()["id"]
    assert client.get(f"/api/salons/{s3_id}/settings", headers=h_admin).status_code == 200

    # Deactivating staff revokes their refresh tokens
    deact = client.post(f"/api/salons/{s1.id}/staff/{staff1.id}/deactivate", headers=h_owner1, json={})
    assert deact.status_code == 200
    assert client.get(f"/api/salons/{s1.id}/checkins", headers=h_staff1).status_code == 401
    assert RefreshToken.query.filter(RefreshToken.staff_id == staff1.id, RefreshToken.revoked_at.is_(None)).count() == 0


def test_login_rate_limit_and_legacy_password_rehash(app, client, make_salon):
    salon, _ = make_salon()
    staff = Staff(salon_id=salon.id, email="legacy@test.local", role="owner")
    db.session.add(staff)
    db.session.flush()
    db.session.add(
        StaffCredential(
            staff_id=staff.id,
            email="legacy@test.local",
            password_hash=generate_password_hash("LegacyPassword123!"),
        )
    )
    db.session.commit()

    # Legacy Werkzeug hash logs in and transparently upgrades to Argon2id
    ok = client.post("/api/auth/login", json={"email": "legacy@test.local", "password": "LegacyPassword123!"})
    assert ok.status_code == 200
    cred = db.session.get(StaffCredential, staff.id)
    assert cred.password_hash.startswith("$argon2")

    # 5 failed logins trigger 429 lockout
    for _ in range(5):
        r = client.post("/api/auth/login", json={"email": "legacy@test.local", "password": "WrongPassword!"})
        assert r.status_code == 401
    locked = client.post("/api/auth/login", json={"email": "legacy@test.local", "password": "LegacyPassword123!"})
    assert locked.status_code == 429


def test_audit_ledger_immutability_and_health_and_cors(app, client, make_salon, join_customer):
    salon, _ = make_salon()
    join_customer(salon.id)

    # Audit log & consent record cannot be updated or deleted
    log = AuditLog.query.first()
    log.event_type = "tampered"
    with pytest.raises(ImmutableRecordError):
        db.session.commit()
    db.session.rollback()

    consent = ConsentRecord.query.first()
    db.session.delete(consent)
    with pytest.raises(ImmutableRecordError):
        db.session.commit()
    db.session.rollback()

    # Health & Readiness; public default-salon discovery is REMOVED (404) and legacy join is disabled (410)
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/api/public/default-salon").status_code == 404
    assert client.post(f"/api/salons/{salon.id}/join", json={"name": "X", "email": "x@y.com"}).status_code == 410

    # PostgreSQL DB-level immutability triggers (executed when running against Postgres)
    if db.engine.dialect.name == "postgresql":
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        with pytest.raises(DBAPIError):
            db.session.execute(text("UPDATE audit_logs SET event_type = 'evil'"))
            db.session.commit()
        db.session.rollback()
        with pytest.raises(DBAPIError):
            db.session.execute(text("DELETE FROM consent_records"))
            db.session.commit()
        db.session.rollback()
        # Ensure at least one StampLedger row exists so the FOR EACH ROW trigger fires.
        from app.models import Customer
        cust = Customer.query.filter_by(salon_id=salon.id).first()
        db.session.add(StampLedger(salon_id=salon.id, customer_id=cust.id, entry_type="adjustment", delta=1, balance_after=1))
        db.session.commit()
        with pytest.raises(DBAPIError):
            db.session.execute(text("DELETE FROM stamp_ledger"))
            db.session.commit()
        db.session.rollback()

    # CORS allows exact configured origin and does NOT echo evil origin
    ok_cors = client.get(f"/api/salons/{salon.id}/public", headers={"Origin": "http://localhost:3000"})
    assert ok_cors.headers.get("Access-Control-Allow-Origin") == "http://localhost:3000"
    bad_cors = client.get(f"/api/salons/{salon.id}/public", headers={"Origin": "https://evil.example"})
    assert bad_cors.headers.get("Access-Control-Allow-Origin") is None
