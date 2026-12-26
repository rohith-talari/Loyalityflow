"""Step 3 tests: salon registration + email verify, legacy unverified grace, hashed kiosk link, session-only owner API."""
import uuid
from datetime import timedelta
from unittest.mock import patch

from app.extensions import db
from app.models import AuditLog, OwnerEmailCode, Salon, utcnow
from app.security import token_hash


def test_salon_registration_requires_address_and_location_and_verifies_email(app, client):
    # Missing address or GPS -> 400
    missing_addr = client.post(
        "/api/auth/register",
        json={
            "salon_name": "Bloom Spa",
            "email": "bloom@spa.test",
            "password": "StrongPassword123!",
            "latitude": 12.97,
            "longitude": 77.59,
        },
    )
    assert missing_addr.status_code == 400

    missing_loc = client.post(
        "/api/auth/register",
        json={
            "salon_name": "Bloom Spa",
            "address": "12 MG Road, Bengaluru",
            "email": "bloom@spa.test",
            "password": "StrongPassword123!",
        },
    )
    assert missing_loc.status_code == 400

    # Valid registration creates salon (unverified), stores hashed code in owner_email_codes & sends 6-digit OTP
    codes = []
    with patch("app.auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        reg = client.post(
            "/api/auth/register",
            json={
                "salon_name": "Bloom Spa",
                "address": "12 MG Road, Bengaluru",
                "latitude": 12.9716,
                "longitude": 77.5946,
                "timezone": "Asia/Kolkata",
                "email": "owner@bloom.test",
                "password": "StrongPassword123!",
            },
        )
    assert reg.status_code == 201, reg.get_json()
    body = reg.get_json()
    assert body["needs_email_verification"] is True
    assert body["email_verified"] is False
    assert body["verification_sent"] is True
    assert len(codes) == 1 and len(codes[0]) == 6

    sid = uuid.UUID(body["salon_id"])
    owner_h = {"Authorization": f"Bearer {body['access_token']}"}
    salon = db.session.get(Salon, sid)
    assert salon.address == "12 MG Road, Bengaluru"
    assert salon.email == "owner@bloom.test"
    assert salon.email_verified_at is None
    assert salon.latitude == 12.9716 and salon.longitude == 77.5946

    # Code is stored hashed, never plaintext
    code_row = OwnerEmailCode.query.filter_by(salon_id=sid).one()
    assert code_row.code_hash != codes[0]

    # Wrong code rejected
    bad = client.post("/api/auth/email/verify-code", headers=owner_h, json={"code": "000000" if codes[0] != "000000" else "111111"})
    assert bad.status_code == 401

    # Correct code verifies salon email
    ok = client.post("/api/auth/email/verify-code", headers=owner_h, json={"code": codes[0]})
    assert ok.status_code == 200 and ok.get_json()["email_verified"] is True
    db.session.refresh(salon)
    assert salon.email_verified_at is not None
    assert AuditLog.query.filter_by(salon_id=sid, event_type="salon.email_verified").count() == 1

    # Code cannot be reused
    reuse = client.post("/api/auth/email/verify-code", headers=owner_h, json={"code": codes[0]})
    assert reuse.status_code == 401


def test_legacy_unverified_salon_keeps_login_and_qr_working_then_verifies(app, client, make_salon, make_staff):
    salon, _ = make_salon(name="Legacy Salon")
    salon.email = "legacy@old.local"
    salon.email_verified_at = None
    db.session.commit()
    make_staff("legacy@old.local", role="owner", salon=salon)

    # Login still succeeds (NOT locked out!) and flags needs_email_verification
    login = client.post("/api/auth/login", json={"email": "legacy@old.local", "password": "StrongPassword123!"})
    assert login.status_code == 200, login.get_json()
    assert login.get_json()["needs_email_verification"] is True
    h = {"Authorization": f"Bearer {login.get_json()['access_token']}"}

    # QR display keeps working while unverified
    qr = client.get("/api/owner/display-qr", headers=h)
    assert qr.status_code == 200 and qr.get_json()["salon_id"] == str(salon.id)

    # Owner verifies with updated real email address
    codes = []
    with patch("app.auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        req = client.post("/api/auth/email/request-code", headers=h, json={"email": "owner@realsalon.test"})
    assert req.status_code == 200
    ver = client.post("/api/auth/email/verify-code", headers=h, json={"code": codes[0]})
    assert ver.status_code == 200 and ver.get_json()["email"] == "owner@realsalon.test"

    me = client.get("/api/auth/me", headers=h).get_json()["user"]
    assert me["email_verified"] is True and me["needs_email_verification"] is False


def test_kiosk_link_hashed_scoped_regenerable_revocable_and_session_only_owner_api(
    app, client, make_salon, make_staff, bearer_headers
):
    salon_a, _ = make_salon(name="Kiosk Salon A")
    salon_b, _ = make_salon(name="Kiosk Salon B")
    make_staff("owner-a@kiosk.test", role="owner", salon=salon_a)
    make_staff("owner-b@kiosk.test", role="owner", salon=salon_b)
    a_h = bearer_headers("owner-a@kiosk.test")
    b_h = bearer_headers("owner-b@kiosk.test")

    # Unauthenticated display-qr denied (fresh client with no login cookies)
    anon = app.test_client()
    assert anon.get(f"/api/salons/{salon_a.id}/display-qr").status_code == 401
    assert anon.get("/api/kiosk/display-qr").status_code == 401

    # Browser-sent salon_id query param is IGNORED on session-only owner endpoints!
    spoof_qr = anon.get(f"/api/owner/display-qr?salonId={salon_b.id}", headers=a_h)
    assert spoof_qr.status_code == 200 and spoof_qr.get_json()["salon_id"] == str(salon_a.id)

    # Generate kiosk link for Salon A (spoofing Salon B in body/query is IGNORED)
    gen1 = anon.post(f"/api/owner/kiosk-link?salonId={salon_b.id}", headers=a_h, json={"salon_id": str(salon_b.id)})
    assert gen1.status_code == 201
    tok1 = gen1.get_json()["kiosk_path"].split("kiosk=")[1]
    assert anon.get("/api/owner/kiosk-link", headers=b_h).get_json()["enabled"] is False

    # Stored ONLY hashed in DB (never plaintext)
    db.session.refresh(salon_a)
    assert salon_a.kiosk_token_hash == token_hash(tok1)
    assert salon_a.kiosk_token_hash != tok1

    # GET status never reveals the token again
    st = anon.get("/api/owner/kiosk-link", headers=a_h).get_json()
    assert st["enabled"] is True and "kiosk_url" not in st and tok1 not in str(st)

    # Valid kiosk token shows ONLY Salon A's QR
    k_ok = anon.get(f"/api/kiosk/display-qr?kiosk={tok1}")
    assert k_ok.status_code == 200 and k_ok.get_json()["salon_id"] == str(salon_a.id)
    assert anon.get(f"/api/salons/{salon_a.id}/display-qr?kiosk={tok1}").status_code == 200
    assert anon.get(f"/api/salons/{salon_b.id}/display-qr?kiosk={tok1}").status_code == 403

    # Kiosk token CANNOT be used as Bearer auth on any owner endpoint
    k_bearer = {"Authorization": f"Bearer {tok1}"}
    for path in (
        f"/api/salons/{salon_a.id}/customers",
        f"/api/salons/{salon_a.id}/services",
        f"/api/salons/{salon_a.id}/settings",
        f"/api/salons/{salon_a.id}/checkins",
    ):
        assert anon.get(path, headers=k_bearer).status_code in (401, 403)

    # Tampered token rejected
    assert anon.get(f"/api/kiosk/display-qr?kiosk={tok1}x").status_code == 401

    # Regenerating invalidates old link immediately
    gen2 = anon.post("/api/owner/kiosk-link", headers=a_h, json={})
    tok2 = gen2.get_json()["kiosk_path"].split("kiosk=")[1]
    assert tok2 != tok1
    assert anon.get(f"/api/kiosk/display-qr?kiosk={tok1}").status_code == 401
    assert anon.get(f"/api/kiosk/display-qr?kiosk={tok2}").status_code == 200

    # Revoking kills active link immediately
    rev = anon.delete("/api/owner/kiosk-link", headers=a_h)
    assert rev.status_code == 200 and rev.get_json()["enabled"] is False
    assert anon.get(f"/api/kiosk/display-qr?kiosk={tok2}").status_code == 401
    assert AuditLog.query.filter_by(salon_id=salon_a.id, event_type="salon.kiosk_link_revoked").count() == 1
