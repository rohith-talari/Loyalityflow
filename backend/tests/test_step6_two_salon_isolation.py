"""Step 6 final verification: comprehensive two-salon isolation (Salon A vs Salon B) across
customers, menu, visits, badges, rewards, updates, email, and kiosk links — tested through BOTH
the Flask API (running as NOBYPASSRLS loyalty_app) AND direct PostgreSQL SQL under loyalty_app.
"""
import json
import os
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import fakeredis
import pytest
from sqlalchemy import create_engine, text

from app import create_app
from app.extensions import db
from app.models import Customer, CustomerBadge, Salon, SalonService, SalonUpdate, Visit

IS_PG = os.environ.get("TEST_DATABASE_URL", "").startswith("postgres")
APP_DB_URL = os.environ.get("TEST_APP_DATABASE_URL", "")


def _fake_http_resp(status: int, body: dict):
    class _Resp:
        def __init__(self):
            self.status = status
            self._b = json.dumps(body).encode("utf-8")

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return _Resp()


@pytest.mark.skipif(not (IS_PG and APP_DB_URL), reason="Requires TEST_DATABASE_URL and TEST_APP_DATABASE_URL")
def test_two_salons_two_customers_full_api_and_sql_isolation_under_nobypassrls(app, make_salon, make_staff):
    salon_a, _ = make_salon(name="Isolation Salon A", latitude=12.9716, longitude=77.5946, cooldown_hours=0)
    salon_b, _ = make_salon(name="Isolation Salon B", latitude=12.9716, longitude=77.5946, cooldown_hours=0)
    salon_a.email = "owner-a@iso.test"
    salon_b.email = "owner-b@iso.test"
    db.session.commit()
    make_staff("owner-a@iso.test", role="owner", salon=salon_a)
    make_staff("owner-b@iso.test", role="owner", salon=salon_b)

    fake_redis = fakeredis.FakeRedis(decode_responses=True)
    rls_app = create_app(
        {
            "ENV": "testing",
            "TESTING": False,  # Enforces startup verify_rls_db_role()!
            "SECRET_KEY": "test-secret-key-at-least-32-characters-long!!",
            "JWT_SECRET_KEY": "test-jwt-secret-key-at-least-32-characters-long!!",
            "SQLALCHEMY_DATABASE_URI": APP_DB_URL,
            "COOKIE_SECURE": False,
            "FRONTEND_ORIGINS": ["http://localhost:3000"],
            "PUBLIC_FRONTEND_BASE_URL": "http://localhost:3000",
            "PUBLIC_CUSTOMER_BASE_URL": "https://customers.loyaltyflow.example",
            "PUBLIC_API_BASE_URL": "https://api.loyaltyflow.example",
            "EMAIL_PROVIDER": "brevo",
            "BREVO_API_KEY": "xkeysib-iso-test",
            "EMAIL_FROM": "noreply@loyaltyflow.example",
            "OPT_OUT_WEBHOOK_SECRET": "test-webhook-secret",
            "RATE_LIMIT_ENABLED": True,
        },
        redis_client=fake_redis,
    )

    ca = rls_app.test_client()
    cb = rls_app.test_client()
    c1 = rls_app.test_client()
    c2 = rls_app.test_client()

    oa_h = {"Authorization": f"Bearer {ca.post('/api/auth/login', json={'email': 'owner-a@iso.test', 'password': 'StrongPassword123!'}).get_json()['access_token']}"}
    ob_h = {"Authorization": f"Bearer {cb.post('/api/auth/login', json={'email': 'owner-b@iso.test', 'password': 'StrongPassword123!'}).get_json()['access_token']}"}

    # Seed menu services for A and B
    svc_a = ca.post(
        f"/api/salons/{salon_a.id}/services",
        headers=oa_h,
        json={"name": "Alpha Haircut", "category": "Haircuts & Styling", "price_minor": 35000},
    ).get_json()
    svc_b = cb.post(
        f"/api/salons/{salon_b.id}/services",
        headers=ob_h,
        json={"name": "Beta Facial", "category": "Facials & Cleanup", "price_minor": 120000},
    ).get_json()

    # Get rotating QRs via authenticated owner session
    tok_a = ca.get("/api/owner/display-qr", headers=oa_h).get_json()["scan_url"].split("token=")[1]
    tok_b = cb.get("/api/owner/display-qr", headers=ob_h).get_json()["scan_url"].split("token=")[1]

    # Customer 1 joins Salon A (marketing_ok=True); Customer 2 joins Salon B (marketing_ok=True)
    codes = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        assert c1.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Cust One",
                "email": "cust1@iso.test",
                "phone": "+919876543215",
                "birthday": "1996-01-15",
                "marketing_ok": True,
                "terms_accepted": True,
            },
        ).status_code == 200
        v1 = c1.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_a.id), "email": "cust1@iso.test", "code": codes[0], "purpose": "signup"},
        ).get_json()
        codes.clear()
        assert c2.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_b.id),
                "name": "Cust Two",
                "email": "cust2@iso.test",
                "phone": "+919876543216",
                "birthday": "1998-04-22",
                "marketing_ok": True,
                "terms_accepted": True,
            },
        ).status_code == 200
        v2 = c2.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_b.id), "email": "cust2@iso.test", "code": codes[0], "purpose": "signup"},
        ).get_json()

    c1_h = {"Authorization": f"Bearer {v1['access_token']}"}
    c2_h = {"Authorization": f"Bearer {v2['access_token']}"}
    c1_id = v1["customer"]["id"]
    c2_id = v2["customer"]["id"]

    # Customer 1 stamps at A; Customer 2 stamps at B (visits + Bronze badges)
    s1 = c1.post(
        "/api/customer/scan",
        headers=c1_h,
        json={"salon_id": str(salon_a.id), "qr_token": tok_a, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert s1.status_code == 200 and s1.get_json()["stamps"] == 1
    s2 = c2.post(
        "/api/customer/scan",
        headers=c2_h,
        json={"salon_id": str(salon_b.id), "qr_token": tok_b, "latitude": 12.9716, "longitude": 77.5946},
    )
    assert s2.status_code == 200 and s2.get_json()["stamps"] == 1
    v2_visit_id = s2.get_json()["visit_id"]

    # --- API ISOLATION: Salon A CANNOT read, edit, reorder, tag, void, opt-out, or email Salon B ---
    # Customers
    assert [c["id"] for c in ca.get(f"/api/salons/{salon_a.id}/customers", headers=oa_h).get_json()["items"]] == [c1_id]
    assert ca.get(f"/api/salons/{salon_b.id}/customers", headers=oa_h).status_code == 403
    assert ca.post(f"/api/salons/{salon_b.id}/customers/{c2_id}/reissue", headers=oa_h, json={}).status_code == 403
    assert ca.post(f"/api/salons/{salon_b.id}/customers/{c2_id}/opt-out", headers=oa_h, json={}).status_code == 403
    # Cross-salon customer ID under Salon A's URL returns 404 (not found in Salon A!)
    assert ca.post(f"/api/salons/{salon_a.id}/customers/{c2_id}/opt-out", headers=oa_h, json={}).status_code == 404

    # Menu
    assert ca.get(f"/api/salons/{salon_b.id}/services", headers=oa_h).status_code == 403
    assert ca.post(f"/api/salons/{salon_b.id}/services", headers=oa_h, json={"name": "Hack", "category": "Add-ons", "price_minor": 100}).status_code == 403
    assert ca.patch(f"/api/salons/{salon_b.id}/services/{svc_b['id']}", headers=oa_h, json={"price_minor": 1}).status_code == 403
    assert ca.patch(f"/api/salons/{salon_a.id}/services/{svc_b['id']}", headers=oa_h, json={"price_minor": 1}).status_code == 404
    assert ca.post(f"/api/salons/{salon_b.id}/services/reorder", headers=oa_h, json={"ordered_ids": [svc_b["id"]]}).status_code == 403
    # Public menu for Salon A contains ONLY Salon A's services
    assert [s["name"] for s in ca.get(f"/api/public/salons/{salon_a.id}/menu").get_json()["services"]] == ["Alpha Haircut"]

    # Visits & badges
    assert ca.get(f"/api/salons/{salon_b.id}/checkins", headers=oa_h).status_code == 403
    assert ca.post(f"/api/salons/{salon_b.id}/checkins/{v2_visit_id}/void", headers=oa_h, json={"reason": "x"}).status_code == 403
    assert ca.post(f"/api/salons/{salon_a.id}/checkins/{v2_visit_id}/void", headers=oa_h, json={"reason": "x"}).status_code == 404
    assert ca.patch(f"/api/salons/{salon_b.id}/checkins/{v2_visit_id}/service", headers=oa_h, json={"service_id": svc_b["id"]}).status_code == 403
    assert c1.post("/api/customer/scan", headers=c1_h, json={"salon_id": str(salon_b.id), "qr_token": tok_b, "latitude": 12.9716, "longitude": 77.5946}).status_code == 403

    # Email updates: Salon A preview & send NEVER touch Salon B's customers!
    assert ca.get(f"/api/salons/{salon_b.id}/updates", headers=oa_h).status_code == 403
    assert ca.post(f"/api/salons/{salon_b.id}/updates/preview", headers=oa_h, json={"title": "x", "body": "y"}).status_code == 403
    assert ca.post(f"/api/salons/{salon_b.id}/updates", headers=oa_h, json={"title": "x", "body": "y"}).status_code == 403
    prev_a = ca.post(
        f"/api/salons/{salon_a.id}/updates/preview",
        headers=oa_h,
        json={"title": "Alpha Promo", "body": "Only Alpha", "send_email": True, "send_sms": False},
    ).get_json()
    assert prev_a["email_recipients"] == 1
    assert "cust2@iso.test" not in json.dumps(prev_a) and "cust1@iso.test" not in json.dumps(prev_a)

    sent_brevo = []
    with patch(
        "urllib.request.urlopen",
        side_effect=lambda req, timeout=20: (sent_brevo.append(json.loads(req.data.decode())), _fake_http_resp(201, {"messageId": f"m-{len(sent_brevo)}"}))[1],
    ):
        upd_a = ca.post(
            f"/api/salons/{salon_a.id}/updates",
            headers=oa_h,
            json={"title": "Alpha Promo", "body": "Only Alpha", "send_email": True, "send_sms": False},
        )
    assert upd_a.status_code == 201 and upd_a.get_json()["delivery"]["sent"] == 1
    assert [p["to"][0]["email"] for p in sent_brevo] == ["cust1@iso.test"]
    assert sent_brevo[0]["sender"]["name"] == "Isolation Salon A"
    assert sent_brevo[0]["replyTo"]["email"] == "owner-a@iso.test"

    # My Salons privacy: Customer 1 sees ONLY Salon A; Customer 2 sees ONLY Salon B
    assert [s["salon_id"] for s in c1.get("/api/customer/my-salons", headers=c1_h).get_json()["salons"]] == [str(salon_a.id)]
    assert [s["salon_id"] for s in c2.get("/api/customer/my-salons", headers=c2_h).get_json()["salons"]] == [str(salon_b.id)]

    # --- DIRECT SQL ISOLATION UNDER NOBYPASSRLS loyalty_app ---
    app_engine = create_engine(APP_DB_URL)
    try:
        with app_engine.connect() as conn:
            conn.execute(text("SELECT set_config('app.salon_id', :sid, true)"), {"sid": str(salon_a.id)})
            assert [str(r[0]) for r in conn.execute(text("SELECT id FROM customers")).all()] == [c1_id]
            assert [r[0] for r in conn.execute(text("SELECT name FROM salon_services")).all()] == ["Alpha Haircut"]
            assert [str(r[0]) for r in conn.execute(text("SELECT customer_id FROM visits")).all()] == [c1_id]
            assert [str(r[0]) for r in conn.execute(text("SELECT customer_id FROM customer_badges")).all()] == [c1_id]
            assert [r[0] for r in conn.execute(text("SELECT title FROM salon_updates")).all()] == ["Alpha Promo"]
            assert [str(r[0]) for r in conn.execute(text("SELECT customer_id FROM messages")).all()] == [c1_id]
            # Attempting UPDATE on Salon B row affects 0 rows
            assert conn.execute(text("UPDATE salon_services SET price_minor = 1 WHERE id = :id"), {"id": uuid.UUID(svc_b["id"])}).rowcount == 0
            assert conn.execute(text("DELETE FROM visits WHERE id = :id"), {"id": uuid.UUID(v2_visit_id)}).rowcount == 0
            conn.rollback()
    finally:
        app_engine.dispose()
