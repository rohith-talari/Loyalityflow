"""Tests for multi-salon QR uniqueness, mandatory signup fields, phone OTP, and honest OTP email errors."""
from datetime import date, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from app.email_provider import EmailSendResult
from app.qr_service import ensure_daily_qr, validate_daily_token


def _extract_token(scan_url: str) -> str:
    return parse_qs(urlparse(scan_url).query)["token"][0]


def test_two_simultaneous_salons_get_unique_non_overlapping_qrs(app, make_salon, make_staff):
    salon_a, _ = make_salon(name="Salon Alpha")
    salon_b, _ = make_salon(name="Salon Beta")
    make_staff("alpha@qr.test", role="owner", salon=salon_a)
    make_staff("beta@qr.test", role="owner", salon=salon_b)

    ca = app.test_client()
    cb = app.test_client()
    la = ca.post("/api/auth/login", json={"email": "alpha@qr.test", "password": "StrongPassword123!"})
    lb = cb.post("/api/auth/login", json={"email": "beta@qr.test", "password": "StrongPassword123!"})
    assert la.status_code == 200 and lb.status_code == 200
    ha = {"Authorization": f"Bearer {la.get_json()['access_token']}"}
    hb = {"Authorization": f"Bearer {lb.get_json()['access_token']}"}

    # Even if the browser passes the other salon's ID in query params, /api/owner/display-qr binds to the session salon.
    qa = ca.get(f"/api/owner/display-qr?salonId={salon_b.id}", headers=ha).get_json()
    qb = cb.get(f"/api/owner/display-qr?salonId={salon_a.id}", headers=hb).get_json()

    assert qa["salon_id"] == str(salon_a.id)
    assert qb["salon_id"] == str(salon_b.id)

    tok_a = _extract_token(qa["scan_url"])
    tok_b = _extract_token(qb["scan_url"])
    assert tok_a != tok_b
    assert qa["scan_url"] != qb["scan_url"]
    assert qa["qr_data_url"] != qb["qr_data_url"]
    assert f"salon={salon_a.id}" in qa["scan_url"]
    assert f"salon={salon_b.id}" in qb["scan_url"]

    # Cross-salon direct endpoint access must be denied.
    assert ca.get(f"/api/salons/{salon_b.id}/display-qr", headers=ha).status_code in (401, 403)
    assert cb.get(f"/api/salons/{salon_a.id}/display-qr", headers=hb).status_code in (401, 403)

    # Tokens must validate strictly against their owning salon only.
    with app.app_context():
        assert validate_daily_token(salon_a, tok_a) is not None
        assert validate_daily_token(salon_b, tok_b) is not None
        assert validate_daily_token(salon_b, tok_a) is None
        assert validate_daily_token(salon_a, tok_b) is None


def test_qr_token_collision_guard_retries(app, make_salon):
    salon_a, _ = make_salon(name="First Studio")
    salon_b, _ = make_salon(name="Second Studio")
    with app.app_context():
        _, tok_a = ensure_daily_qr(salon_a)
        seq = iter([tok_a, "unique-token-after-collision-1234567890"])
        with patch("app.qr_service.new_token", side_effect=lambda _n=32: next(seq)):
            _, tok_b = ensure_daily_qr(salon_b)
        assert tok_b != tok_a
        assert tok_b == "unique-token-after-collision-1234567890"


def test_signup_requires_valid_phone_and_date_of_birth(client, make_salon):
    salon, _ = make_salon(name="Trend Salon")
    base = {
        "salon_id": str(salon.id),
        "name": "Asha",
        "email": "asha@example.com",
        "terms_accepted": True,
    }
    assert client.post("/api/customer/auth/signup/request-code", json=base).status_code == 400
    assert (
        client.post(
            "/api/customer/auth/signup/request-code",
            json={**base, "phone": "12345", "birthday": "1996-05-15"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/customer/auth/signup/request-code",
            json={**base, "phone": "+919876543210"},
        ).status_code
        == 400
    )
    future_dob = (date.today() + timedelta(days=5)).isoformat()
    assert (
        client.post(
            "/api/customer/auth/signup/request-code",
            json={**base, "phone": "+919876543210", "birthday": future_dob},
        ).status_code
        == 400
    )

    with patch("app.customer_auth.send_otp_email", return_value=True):
        ok = client.post(
            "/api/customer/auth/signup/request-code",
            json={**base, "phone": "91 98765 43210", "birthday": "1996-05-15"},
        )
    assert ok.status_code == 200, ok.get_json()


def test_phone_otp_verification_and_unconfigured_sms_handling(app, make_salon, customer_headers):
    salon, _ = make_salon(name="Glow Salon")
    headers, cust = customer_headers(salon.id, name="Neha", email="neha@example.com")
    c = app.test_client()
    assert cust["phone_verified"] is False

    # When SMS isn't configured, endpoint returns honest 503 sms_unconfigured.
    with patch("app.customer_auth.sms_provider_status", return_value={"configured": False, "provider": "none"}):
        r_unconf = c.post("/api/customer/auth/phone/request-code", headers=headers, json={})
    assert r_unconf.status_code == 503
    assert r_unconf.get_json()["code"] == "sms_unconfigured"

    # When SMS IS configured, OTP request + verify works and marks phone_verified=True.
    sent = []

    def fake_sms(*, to, text, salon_name=None, salon_code=None, include_opt_out=True, sms_type="marketing"):
        sent.append((to, text, salon_name, include_opt_out, salon_code, sms_type))
        return True

    with (
        patch("app.customer_auth.sms_provider_status", return_value={"configured": True, "provider": "twilio"}),
        patch("app.customer_auth.deliver_sms", side_effect=fake_sms),
    ):
        r_req = c.post("/api/customer/auth/phone/request-code", headers=headers, json={})
        assert r_req.status_code == 200, r_req.get_json()
        assert sent and sent[0][3] is False and str(sent[0][4]).startswith("SLN-")
        code = "".join(ch for ch in sent[0][1].split("is ")[1][:6] if ch.isdigit())
        assert len(code) == 6

        r_bad = c.post("/api/customer/auth/phone/verify-code", headers=headers, json={"code": "000000" if code != "000000" else "111111"})
        assert r_bad.status_code == 401

        r_ok = c.post("/api/customer/auth/phone/verify-code", headers=headers, json={"code": code})
        assert r_ok.status_code == 200 and r_ok.get_json()["phone_verified"] is True

    card = c.get("/api/customer/card", headers=headers).get_json()
    assert card["phone_verified"] is True

    # Changing phone number resets phone_verified back to False until re-verified.
    patched = c.patch("/api/customer/profile", headers=headers, json={"phone": "+919999988888"})
    assert patched.status_code == 200
    assert patched.get_json()["phone_verified"] is False


def test_otp_email_failure_surfaces_redacted_provider_error(app, client, make_salon):
    salon, _ = make_salon(name="Mirror Salon")

    class FailingProvider:
        name = "brevo"

        def send(self, _payload):
            return EmailSendResult(
                ok=False,
                provider="brevo",
                error="HTTP 400: sender not verified xkeysib-secret123456",
            )

    with (
        patch("app.tasks.get_email_provider", return_value=FailingProvider()),
        patch("app.tasks.reserve_email_quota", return_value=(True, None)),
        patch("app.tasks.release_email_quota"),
    ):
        res = client.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon.id),
                "name": "Dev",
                "email": "dev@example.com",
                "phone": "+919876543210",
                "birthday": "1996-05-15",
                "terms_accepted": True,
            },
        )
    assert res.status_code == 502, res.get_json()
    body = res.get_json()
    assert body["code"] == "email_send_failed"
    assert "sender not verified" in body["error"]
    assert "xkeysib-secret123456" not in body["error"]

    with (
        patch("app.tasks.get_email_provider", return_value=FailingProvider()),
        patch("app.tasks.reserve_email_quota", return_value=(False, "quota")),
    ):
        res_q = client.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon.id),
                "name": "Dev Two",
                "email": "dev2@example.com",
                "phone": "+919876543219",
                "birthday": "1996-05-15",
                "terms_accepted": True,
            },
        )
    assert res_q.status_code == 429
    assert res_q.get_json()["code"] == "quota_exhausted"
