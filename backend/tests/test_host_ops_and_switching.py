"""Phase 5 tests: host ops access control, masked log CSV export, SES SigV4 + test-before-switch, safe queue claims, and encrypted backup/restore."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from cryptography.fernet import Fernet

from app.email_provider import EmailPayload, EmailSendResult, build_ses_v2_signed_request, resolve_provider_name
from app.extensions import db
from app.models import (
    AuditLog,
    Customer,
    CustomerProfile,
    HostAdmin,
    HostAdminAuditLog,
    HostAdminSession,
    Message,
    PlatformSettings,
    ServiceStaff,
    Staff,
    utcnow,
)
from app.security import hash_password, new_token, token_hash
from app.tasks import _flush_queued_messages


def _host_session(app, client, email="host@ops.test"):
    now = utcnow()
    host = HostAdmin(id="host", email=email, password_hash=hash_password("StrongHostPass!1"), totp_enabled_at=now, created_at=now, updated_at=now)
    sid = uuid.uuid4()
    jti = new_token(16)
    csrf = new_token(16)
    sess = HostAdminSession(id=sid, jti=jti, refresh_hash=token_hash(new_token(24)), expires_at=now + timedelta(hours=2), created_at=now)
    db.session.add_all([host, sess])
    db.session.commit()
    access = jwt.encode(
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
    client.set_cookie("lfh_access", access)
    client.set_cookie("lfh_csrf", csrf)
    return {"X-CSRF-Token": csrf}


def test_owner_refused_on_all_new_host_ops_routes(app, client, make_salon, make_staff, bearer_headers):
    salon, _ = make_salon(name="Owner Salon")
    make_staff("own@test.local", role="owner", salon=salon)
    h = bearer_headers("own@test.local")

    for path in (
        f"/api/host-admin/salons/{salon.id}/owners",
        f"/api/host-admin/salons/{salon.id}/customers",
        f"/api/host-admin/salons/{salon.id}/visits",
        f"/api/host-admin/salons/{salon.id}/service-staff",
        f"/api/host-admin/salons/{salon.id}/rewards",
        f"/api/host-admin/salons/{salon.id}/referrals",
        f"/api/host-admin/salons/{salon.id}/email-usage",
        f"/api/host-admin/salons/{salon.id}/logs",
        f"/api/host-admin/salons/{salon.id}/logs.csv",
        "/api/host-admin/email-settings",
        "/api/host-admin/system-health",
    ):
        assert client.get(path, headers=h).status_code == 401, path


def test_host_ops_disable_confirm_logs_csv_masking_and_no_secrets(app, client, make_salon, make_staff, join_customer):
    salon, _ = make_salon(name="Ops Salon")
    owner = make_staff("real.owner@example.com", role="owner", salon=salon)
    cust = join_customer(salon.id, name="Priya", email="priya.real@example.com", phone="+919876543210")
    stf = ServiceStaff(salon_id=salon.id, name="Stylist A", phone="+919111122222", is_active=True)
    db.session.add(stf)
    db.session.add(
        AuditLog(
            salon_id=salon.id,
            actor_staff_id=owner.id,
            actor_type="staff",
            event_type="salon.settings_updated",
            metadata_json={"email": "owner.secret@example.com", "phone": "+919999988888", "note": "=SUM(1,2)"},
        )
    )
    db.session.commit()

    csrf_h = _host_session(app, client)

    # Confirm + reason enforced
    bad = client.post(f"/api/host-admin/salons/{salon.id}/status", headers=csrf_h, json={"is_active": False, "confirmed": False, "reason": "test"})
    assert bad.status_code == 400
    bad2 = client.post(f"/api/host-admin/salons/{salon.id}/status", headers=csrf_h, json={"is_active": False, "confirmed": True, "reason": "x"})
    assert bad2.status_code == 400

    # Disable salon, owner, card, and service staff — rows stay intact (never deleted!)
    assert client.post(f"/api/host-admin/salons/{salon.id}/status", headers=csrf_h, json={"is_active": False, "confirmed": True, "reason": "Host review"}).status_code == 200
    assert client.post(f"/api/host-admin/salons/{salon.id}/owners/{owner.id}/status", headers=csrf_h, json={"is_active": False, "confirmed": True, "reason": "Suspend owner"}).status_code == 200
    assert client.post(f"/api/host-admin/salons/{salon.id}/customers/{cust['customer_id']}/status", headers=csrf_h, json={"is_active": False, "confirmed": True, "reason": "Fraud hold"}).status_code == 200
    assert client.post(f"/api/host-admin/salons/{salon.id}/service-staff/{stf.id}/status", headers=csrf_h, json={"is_active": False, "confirmed": True, "reason": "Left salon"}).status_code == 200

    # Verify masked outputs and ZERO passwords/hashes/raw emails
    owners_r = client.get(f"/api/host-admin/salons/{salon.id}/owners").get_json()["items"]
    assert "real.owner@example.com" not in str(owners_r) and "password" not in str(owners_r).lower()
    custs_r = client.get(f"/api/host-admin/salons/{salon.id}/customers").get_json()["items"]
    assert "priya.real@example.com" not in str(custs_r) and "9876543210" not in str(custs_r)
    assert db.session.get(Customer, uuid.UUID(cust["customer_id"])) is not None
    assert db.session.get(Staff, owner.id) is not None

    # Download masked CSV logs -> formula escaped, contacts masked, download audited!
    csv_r = client.get(f"/api/host-admin/salons/{salon.id}/logs.csv?event_type=settings")
    assert csv_r.status_code == 200
    txt = csv_r.get_data(as_text=True)
    assert "owner.secret@example.com" not in txt
    assert "9999988888" not in txt
    assert "o***@e***.com" in txt
    assert "******8888" in txt
    assert HostAdminAuditLog.query.filter_by(action="host.salon_logs_exported_csv", target_salon_id=salon.id).count() == 1

    # System health & retention update (no secret values leaked)
    app.config["BREVO_API_KEY"] = "xkeysib-super-secret-value-never-leak"
    health = client.get("/api/host-admin/system-health")
    assert health.status_code == 200
    assert "xkeysib-super-secret-value-never-leak" not in health.get_data(as_text=True)
    assert health.get_json()["env_keys_present"]["brevo_api_key"] is True
    ret = client.patch("/api/host-admin/retention", headers=csrf_h, json={"audit_retention_days": 180, "confirmed": True, "reason": "Policy update"})
    assert ret.status_code == 200 and ret.get_json()["audit_retention_days"] == 180


def test_ses_sigv4_provider_switching_and_queue_no_duplicate_send(app, client, make_salon, join_customer, monkeypatch):
    # 1. Verify AWS SigV4 request builder produces valid HTTPS endpoint & headers without boto3
    ep, body, hdrs = build_ses_v2_signed_request(
        payload=EmailPayload(
            to="user@example.com",
            subject="Hello",
            text="Body",
            from_email="noreply@example.com",
            from_name="LoyaltyFlow",
            unsubscribe_url="https://api.example.com/unsub",
        ),
        access_key="AKIA_TEST_KEY",
        secret_key="TEST_SECRET_KEY",
        region="ap-south-1",
    )
    assert ep == "https://email.ap-south-1.amazonaws.com/v2/email/outbound-emails"
    assert hdrs["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST_KEY/")
    assert b"FromEmailAddress" in body

    # 2. Switching provider MUST fail until a test email passes for that exact provider + sender
    csrf_h = _host_session(app, client)
    refused = client.post(
        "/api/host-admin/email-settings/switch",
        headers=csrf_h,
        json={"provider": "ses", "from_email": "noreply@verified.test", "confirmed": True, "reason": "Move to SES"},
    )
    assert refused.status_code == 409

    # Mock SES adapter send so no real network call is needed
    class _FakeAdapter:
        def send(self, _payload):
            return EmailSendResult(ok=True, provider="ses", provider_message_id="ses-msg-1")

    monkeypatch.setattr("app.host_admin_ops.build_provider_by_name", lambda *_a, **_kw: _FakeAdapter())
    t_ok = client.post(
        "/api/host-admin/email-settings/test",
        headers=csrf_h,
        json={"provider": "ses", "from_email": "noreply@verified.test", "ses_region": "ap-south-1", "test_to": "host@example.com"},
    )
    assert t_ok.status_code == 200

    # Wrong sender still refused!
    refused2 = client.post(
        "/api/host-admin/email-settings/switch",
        headers=csrf_h,
        json={"provider": "ses", "from_email": "other@verified.test", "confirmed": True, "reason": "Mismatch"},
    )
    assert refused2.status_code == 409

    # Exact provider + sender succeeds!
    sw = client.post(
        "/api/host-admin/email-settings/switch",
        headers=csrf_h,
        json={"provider": "ses", "from_email": "noreply@verified.test", "ses_region": "ap-south-1", "confirmed": True, "reason": "SES ready"},
    )
    assert sw.status_code == 200
    assert resolve_provider_name(app.config) == "ses"

    # 3. Queued SMS message survives switch and sends exactly once across two flush calls;
    #    legacy queued promotional email is strictly suppressed (Brevo = one-time codes only).
    salon, _ = make_salon(name="Queue Salon")
    cust = join_customer(salon.id, name="Q1", email="q1@example.com", phone="+919876543210", marketing_ok=True, sms_ok=True)
    prof = db.session.get(CustomerProfile, uuid.UUID(cust["customer_id"]))
    prof.marketing_ok = True
    prof.sms_ok = True
    prof.phone = "+919876543210"
    msg_email = Message(
        salon_id=salon.id,
        customer_id=uuid.UUID(cust["customer_id"]),
        kind="salon_update",
        channel="email",
        priority="marketing",
        key="switch-q-email-suppressed",
        subject="Update",
        text="Legacy promo email",
        status="queued",
    )
    msg_sms = Message(
        salon_id=salon.id,
        customer_id=uuid.UUID(cust["customer_id"]),
        kind="salon_update",
        channel="sms",
        priority="marketing",
        key="switch-q-1",
        subject="Update",
        text="Queued before switch",
        status="queued",
    )
    db.session.add_all([msg_email, msg_sms])
    db.session.commit()

    sent_email = []
    sent_sms = []
    now = utcnow()
    _flush_queued_messages(
        ref_now=now,
        sender=lambda **kw: sent_email.append(kw["to"]) or True,
        sms_sender=lambda **kw: sent_sms.append(kw["to"]) or True,
    )
    _flush_queued_messages(
        ref_now=now,
        sender=lambda **kw: sent_email.append(kw["to"]) or True,
        sms_sender=lambda **kw: sent_sms.append(kw["to"]) or True,
    )
    assert sent_email == []
    assert sent_sms == ["+919876543210"]


def test_encrypted_backup_and_restore_roundtrip_and_zero_hardcoded_urls():
    # 1. Zero hardcoded production URLs in apps/
    repo_root = Path(__file__).resolve().parents[2]
    for rel in ("apps/customer/app/page.tsx", "apps/owner/app/page.tsx"):
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert "loyalityflow-owner.onrender.com" not in text
        assert "loyalityflow-customer.onrender.com" not in text

    # 2. Encrypted backup + checksum-verified scratch restore test
    key = Fernet.generate_key().decode("utf-8")
    env = {**os.environ, "BACKUP_ENCRYPTION_KEY": key}
    with tempfile.TemporaryDirectory(prefix="lf_bak_test_") as tmp:
        src_db = Path(tmp) / "src.db"
        bak_file = Path(tmp) / "src.enc"
        rst_db = Path(tmp) / "rst.db"
        import sqlite3
        con = sqlite3.connect(src_db)
        con.execute("CREATE TABLE salons (id TEXT PRIMARY KEY, name TEXT)")
        con.execute("INSERT INTO salons VALUES ('1', 'Alpha'), ('2', 'Beta')")
        con.commit()
        con.close()

        scripts = repo_root / "backend" / "scripts"
        r1 = subprocess.run([sys.executable, str(scripts / "db_backup.py"), "--sqlite-file", str(src_db), "--out", str(bak_file)], env=env, capture_output=True, text=True)
        assert r1.returncode == 0, r1.stderr
        r2 = subprocess.run(
            [sys.executable, str(scripts / "db_restore_test.py"), "--backup", str(bak_file), "--manifest", str(bak_file) + ".manifest.json", "--sqlite-out", str(rst_db)],
            env=env,
            capture_output=True,
            text=True,
        )
        assert r2.returncode == 0, r2.stderr
        assert '"salons": 2' in r2.stdout
