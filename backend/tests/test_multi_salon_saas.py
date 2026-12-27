"""Tests for multi-salon SaaS administration, separate logins, and customer multi-card onboarding."""
from datetime import date

from app.extensions import db
from app.models import CustomerProfile, LoyaltyProgram, Salon, Staff, StaffCredential
from app.security import format_salon_code, hash_password


def _make_platform_admin(email="admin@platform.test", password="AdminPassword123!"):
    admin = Staff(salon_id=None, email=email, full_name="Platform Admin", role="platform_admin")
    db.session.add(admin)
    db.session.flush()
    db.session.add(
        StaffCredential(
            staff_id=admin.id,
            salon_id=None,
            email=email,
            password_hash=hash_password(password),
        )
    )
    db.session.commit()
    return admin


def test_platform_admin_multi_salon_directory_create_and_pause(app, make_salon, make_staff, bearer_headers):
    _make_platform_admin()
    admin_h = bearer_headers("admin@platform.test", password="AdminPassword123!")

    # Provision two independent salons through the admin API with full metadata & owner logins.
    c = app.test_client()
    r1 = c.post(
        "/api/admin/salons",
        headers=admin_h,
        json={
            "name": "Velvet Cuts",
            "address": "12 Jubilee Hills, Hyderabad",
            "email": "hello@velvet.test",
            "latitude": 17.4326,
            "longitude": 78.4071,
            "timezone": "Asia/Kolkata",
            "stamps_required": 6,
            "reward_name": "Free blowout",
            "owner_email": "owner@velvet.test",
            "owner_password": "VelvetPassword123!",
        },
    )
    assert r1.status_code == 201, r1.get_json()
    s1 = r1.get_json()
    assert s1["salon_code"] == format_salon_code(s1["id"])

    r2 = c.post(
        "/api/admin/salons",
        headers=admin_h,
        json={
            "name": "Amber Studio",
            "timezone": "Asia/Kolkata",
            "owner_email": "owner@amber.test",
            "owner_password": "AmberPassword123!",
        },
    )
    assert r2.status_code == 201, r2.get_json()
    s2 = r2.get_json()
    assert s2["salon_code"] != s1["salon_code"]

    # Admin directory lists both with salon_code.
    listed = c.get("/api/admin/salons", headers=admin_h)
    assert listed.status_code == 200
    items = listed.get_json()["items"]
    names = {it["name"]: it for it in items}
    assert "Velvet Cuts" in names and "Amber Studio" in names
    assert names["Velvet Cuts"]["salon_code"] == s1["salon_code"]
    assert names["Velvet Cuts"]["staff_count"] == 1

    # Admin can pause and re-activate a salon.
    paused = c.patch(f"/api/admin/salons/{s2['id']}", headers=admin_h, json={"is_active": False})
    assert paused.status_code == 200 and paused.get_json()["is_active"] is False
    reactivated = c.patch(f"/api/admin/salons/{s2['id']}", headers=admin_h, json={"is_active": True})
    assert reactivated.status_code == 200 and reactivated.get_json()["is_active"] is True

    # Non-admin owner cannot access platform admin directory or pause salons.
    c.delete_cookie("lf_access")
    owner_a_login = c.post(
        "/api/auth/login",
        json={"email": "owner@velvet.test", "password": "VelvetPassword123!"},
    )
    assert owner_a_login.status_code == 200
    owner_a_h = {"Authorization": f"Bearer {owner_a_login.get_json()['access_token']}"}
    assert c.get("/api/admin/salons", headers=owner_a_h).status_code == 403
    assert c.patch(f"/api/admin/salons/{s2['id']}", headers=owner_a_h, json={"is_active": False}).status_code == 403

    # Verify salon 1 defaults carried email/reply_to/GPS/reward properly.
    with app.app_context():
        sal1 = db.session.get(Salon, s1["id"])
        prog1 = LoyaltyProgram.query.filter_by(salon_id=sal1.id).one()
        assert sal1.address == "12 Jubilee Hills, Hyderabad"
        assert sal1.reply_to_email == "hello@velvet.test"
        assert sal1.latitude is not None and sal1.longitude is not None
        assert prog1.stamps_required == 6 and prog1.reward_name == "Free blowout"


def test_one_tap_join_second_salon_carries_phone_dob_and_isolates_consent(app, make_salon, customer_headers):
    salon_a, _ = make_salon(name="Salon One")
    salon_b, _ = make_salon(name="Salon Two")

    headers_a, cust_a = customer_headers(
        salon_a.id,
        name="Riya Sharma",
        email="riya@multi.test",
        phone="+919876543210",
        marketing_ok=True,
        sms_ok=True,
    )
    with app.app_context():
        prof_a = db.session.get(CustomerProfile, cust_a["id"])
        prof_a.birthday = date(1997, 8, 14)
        db.session.commit()

    c = app.test_client()
    joined = c.post(
        "/api/customer/auth/join-salon",
        headers=headers_a,
        json={"salon_id": str(salon_b.id)},
    )
    assert joined.status_code == 201, joined.get_json()
    jbody = joined.get_json()
    assert jbody["status"] == "joined"
    assert jbody["salon_id"] == str(salon_b.id)
    assert jbody["customer"]["member_code"] != cust_a["member_code"]

    # Phone and DOB carried over, while marketing & SMS opt-in stay False for Salon Two.
    card_b = c.get(
        "/api/customer/card",
        headers={"Authorization": f"Bearer {jbody['access_token']}"},
    )
    assert card_b.status_code == 200
    cb = card_b.get_json()
    assert cb["phone"] == "+919876543210"
    assert cb["birthday"] == "1997-08-14"
    assert cb["marketing_ok"] is False
    assert cb["sms_ok"] is False

    # My Cards lists both salons with distinct salon_code and member_code.
    my_salons = c.get(
        "/api/customer/my-salons",
        headers={"Authorization": f"Bearer {jbody['access_token']}"},
    ).get_json()
    assert len(my_salons["salons"]) == 2
    codes = {s["salon_code"] for s in my_salons["salons"]}
    member_codes = {s["member_code"] for s in my_salons["salons"]}
    assert codes == {format_salon_code(salon_a.id), format_salon_code(salon_b.id)}
    assert len(member_codes) == 2
