"""Step 4 tests: unified customer_accounts, verified-only legacy linking, My Salons, removed discovery, and menu sort_order."""
import uuid
from unittest.mock import patch

from app.extensions import db
from app.models import Customer, CustomerAccount, CustomerProfile, SalonService


def test_discovery_removed_and_legacy_join_disabled(app, client, make_salon):
    salon, _ = make_salon(name="Hidden Salon")
    assert client.get("/api/public/default-salon").status_code == 404
    r = client.post(
        f"/api/salons/{salon.id}/join",
        json={"name": "Alice", "email": "alice@example.com", "terms_accepted": True},
    )
    assert r.status_code == 410


def test_legacy_customer_linked_only_after_email_otp_verification(app, client, make_salon, join_customer):
    salon, _ = make_salon(name="Legacy Lounge")
    legacy = join_customer(salon.id, name="Old Client", email="old@client.test")
    cid = uuid.UUID(legacy["customer_id"])
    cust = db.session.get(Customer, cid)
    cust.stamps_balance = 5
    cust.lifetime_stamps = 5
    db.session.commit()

    # Requesting email-first OTP must NOT link the legacy row yet
    codes = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        req = client.post("/api/customer/auth/login/request-code", json={"email": "old@client.test"})
    assert req.status_code == 200
    db.session.refresh(cust)
    assert cust.account_id is None
    assert CustomerAccount.query.filter_by(email="old@client.test").first() is None

    # Wrong code must NOT link the legacy row
    wrong = "000000" if codes[0] != "000000" else "111111"
    bad = client.post("/api/customer/auth/verify-code", json={"email": "old@client.test", "code": wrong, "purpose": "login"})
    assert bad.status_code == 401
    db.session.refresh(cust)
    assert cust.account_id is None

    # Verified code links legacy row, preserves stamps, and exposes salon in My Salons
    ok = client.post("/api/customer/auth/verify-code", json={"email": "old@client.test", "code": codes[0], "purpose": "login"})
    assert ok.status_code == 200, ok.get_json()
    h = {"Authorization": f"Bearer {ok.get_json()['access_token']}"}
    db.session.refresh(cust)
    assert cust.account_id is not None and cust.stamps_balance == 5
    prof = db.session.get(CustomerProfile, cid)
    assert prof.account_id == cust.account_id and prof.email_verified_at is not None

    mine = client.get("/api/customer/my-salons", headers=h).get_json()
    assert [s["salon_id"] for s in mine["salons"]] == [str(salon.id)]
    assert mine["salons"][0]["stamps_balance"] == 5


def test_one_email_multiple_salons_separate_cards_and_my_salons_isolation(app, client, make_salon):
    salon_a, _ = make_salon(name="Salon Alpha")
    salon_b, _ = make_salon(name="Salon Beta")
    salon_c, _ = make_salon(name="Salon Secret")

    # Join Salon A with one email
    c1 = app.test_client()
    codes = []
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        assert c1.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_a.id),
                "name": "Priya",
                "email": "priya@multi.test",
                "phone": "+919876543213",
                "birthday": "1994-11-02",
                "terms_accepted": True,
            },
        ).status_code == 200
        v_a = c1.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_a.id), "email": "priya@multi.test", "code": codes[0], "purpose": "signup"},
        )
    assert v_a.status_code == 201
    acct_id = v_a.get_json()["account_id"]
    card_a = db.session.get(Customer, uuid.UUID(v_a.get_json()["customer"]["id"]))
    card_a.stamps_balance = 3
    card_a.lifetime_stamps = 3
    db.session.commit()

    # Same email logs in at Salon B QR -> creates separate card linked to SAME CustomerAccount!
    codes.clear()
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        assert c1.post(
            "/api/customer/auth/login/request-code",
            json={"salon_id": str(salon_b.id), "email": "priya@multi.test"},
        ).status_code == 200
        v_b = c1.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_b.id), "email": "priya@multi.test", "code": codes[0], "purpose": "login"},
        )
    assert v_b.status_code == 200, v_b.get_json()
    assert v_b.get_json()["account_id"] == acct_id
    assert v_b.get_json()["customer"]["member_code"] != card_a.member_code
    assert v_b.get_json()["customer"]["stamps"] == 0
    h = {"Authorization": f"Bearer {v_b.get_json()['access_token']}"}

    # My Salons lists ONLY Salon A and Salon B (NEVER unjoined Salon Secret!)
    mine = c1.get("/api/customer/my-salons", headers=h).get_json()["salons"]
    assert {s["salon_id"] for s in mine} == {str(salon_a.id), str(salon_b.id)}
    assert str(salon_c.id) not in {s["salon_id"] for s in mine}

    # Switching to unjoined Salon Secret -> 403
    assert c1.post("/api/customer/auth/switch-salon", headers=h, json={"salon_id": str(salon_c.id)}).status_code == 403

    # Switching back to Salon A keeps Salon A's 3 stamps intact
    sw = c1.post("/api/customer/auth/switch-salon", headers=h, json={"salon_id": str(salon_a.id)})
    assert sw.status_code == 200
    assert sw.get_json()["salon_id"] == str(salon_a.id)
    assert sw.get_json()["customer"]["stamps"] == 3

    # Another customer at Salon C only sees Salon C
    c2 = app.test_client()
    codes.clear()
    with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
        assert c2.post(
            "/api/customer/auth/signup/request-code",
            json={
                "salon_id": str(salon_c.id),
                "name": "Ravi",
                "email": "ravi@secret.test",
                "phone": "+919876543214",
                "birthday": "1993-07-09",
                "terms_accepted": True,
            },
        ).status_code == 200
        v_c = c2.post(
            "/api/customer/auth/verify-code",
            json={"salon_id": str(salon_c.id), "email": "ravi@secret.test", "code": codes[0], "purpose": "signup"},
        )
    assert v_c.status_code == 201
    h2 = {"Authorization": f"Bearer {v_c.get_json()['access_token']}"}
    assert [s["salon_id"] for s in c2.get("/api/customer/my-salons", headers=h2).get_json()["salons"]] == [str(salon_c.id)]


def test_menu_sort_order_and_cross_salon_reorder_protection(app, client, make_salon, make_staff, bearer_headers):
    salon_a, _ = make_salon(name="Order Salon A")
    salon_b, _ = make_salon(name="Order Salon B")
    make_staff("oa@order.test", salon=salon_a)
    make_staff("ob@order.test", salon=salon_b)
    ha = bearer_headers("oa@order.test")
    hb = bearer_headers("ob@order.test")

    s1 = client.post(
        f"/api/salons/{salon_a.id}/services",
        headers=ha,
        json={"name": "Alpha Cut", "category": "Haircuts & Styling", "price_minor": 30000},
    ).get_json()
    s2 = client.post(
        f"/api/salons/{salon_a.id}/services",
        headers=ha,
        json={"name": "Zeta Cut", "category": "Haircuts & Styling", "price_minor": 50000},
    ).get_json()
    sb = client.post(
        f"/api/salons/{salon_b.id}/services",
        headers=hb,
        json={"name": "Beta Cut", "category": "Haircuts & Styling", "price_minor": 40000},
    ).get_json()

    # Reorder Zeta Cut before Alpha Cut; attempt to inject Beta Cut's ID (ignored!)
    orig_b_order = db.session.get(SalonService, uuid.UUID(sb["id"])).sort_order
    reord = client.post(
        f"/api/salons/{salon_a.id}/services/reorder",
        headers=ha,
        json={"ordered_ids": [s2["id"], sb["id"], s1["id"]]},
    )
    assert reord.status_code == 200
    pub_a = client.get(f"/api/public/salons/{salon_a.id}/menu").get_json()["services"]
    assert [x["name"] for x in pub_a] == ["Zeta Cut", "Alpha Cut"]

    # Salon B's service order is completely untouched
    db.session.expire_all()
    assert db.session.get(SalonService, uuid.UUID(sb["id"])).sort_order == orig_b_order
    # Owner A cannot reorder Salon B
    assert client.post(f"/api/salons/{salon_b.id}/services/reorder", headers=ha, json={"ordered_ids": [sb["id"]]}).status_code == 403
