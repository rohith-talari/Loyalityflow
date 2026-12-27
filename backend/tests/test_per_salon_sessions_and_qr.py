"""End-to-end tests for per-salon HttpOnly cookie sessions, CSRF/refresh isolation, and per-salon QR data."""
from urllib.parse import parse_qs, urlparse


def _parse_qr(scan_url: str) -> tuple[str, str]:
    qs = parse_qs(urlparse(scan_url).query)
    return qs["salon"][0], qs["token"][0]


def test_two_salon_browser_sessions_refresh_csrf_qr_and_selective_logout(
    app, make_salon, make_staff, customer_headers
):
    salon_a, _ = make_salon(name="Salon Alpha", latitude=17.4326, longitude=78.4071, geofence_radius_meters=200)
    salon_b, _ = make_salon(name="Salon Beta", latitude=17.4500, longitude=78.4200, geofence_radius_meters=200)
    make_staff("alpha@sessions.test", password="AlphaPassword123!", role="owner", salon=salon_a)
    make_staff("beta@sessions.test", password="BetaPassword123!", role="owner", salon=salon_b)

    slot_a = salon_a.id.hex
    slot_b = salon_b.id.hex

    # Single cookie jar simulating ONE browser with two open tabs (Tab 1 -> A, Tab 2 -> B).
    browser = app.test_client()
    la = browser.post("/api/auth/login", json={"email": "alpha@sessions.test", "password": "AlphaPassword123!"})
    lb = browser.post("/api/auth/login", json={"email": "beta@sessions.test", "password": "BetaPassword123!"})
    assert la.status_code == 200 and lb.status_code == 200
    assert la.get_json()["session_slot"] == slot_a
    assert lb.get_json()["session_slot"] == slot_b

    # Distinct HttpOnly cookies coexist for both salons.
    a_set_cookies = [v for k, v in la.headers.items() if k == "Set-Cookie"]
    b_set_cookies = [v for k, v in lb.headers.items() if k == "Set-Cookie"]
    assert any(f"lf_access_{slot_a}=" in v and "HttpOnly" in v for v in a_set_cookies)
    assert any(f"lf_refresh_{slot_a}=" in v and "HttpOnly" in v for v in a_set_cookies)
    assert any(f"lf_csrf_{slot_a}=" in v for v in a_set_cookies)
    assert any(f"lf_access_{slot_b}=" in v and "HttpOnly" in v for v in b_set_cookies)
    assert any(f"lf_refresh_{slot_b}=" in v and "HttpOnly" in v for v in b_set_cookies)
    assert any(f"lf_csrf_{slot_b}=" in v for v in b_set_cookies)

    csrf_a = la.get_json()["csrf_token"]
    csrf_b = lb.get_json()["csrf_token"]

    # /api/auth/sessions lists BOTH salons with zero tokens exposed.
    sess = browser.get("/api/auth/sessions")
    assert sess.status_code == 200
    sess_list = sess.get_json()["sessions"]
    assert {s["slot"] for s in sess_list} == {slot_a, slot_b}
    for s in sess_list:
        assert "access_token" not in s and "refresh_token" not in s and "csrf_token" not in s

    # Without X-Salon-Session when 2+ sessions exist, /api/auth/me fails closed (never guesses).
    assert browser.get("/api/auth/me").status_code == 401
    # Bogus X-Salon-Session also fails closed.
    assert browser.get("/api/auth/me", headers={"X-Salon-Session": "0" * 32}).status_code == 401

    # Each tab reads strictly its own salon session.
    me_a = browser.get("/api/auth/me", headers={"X-Salon-Session": slot_a})
    me_b = browser.get("/api/auth/me", headers={"X-Salon-Session": slot_b})
    assert me_a.status_code == 200 and me_a.get_json()["user"]["salon_id"] == str(salon_a.id)
    assert me_b.status_code == 200 and me_b.get_json()["user"]["salon_id"] == str(salon_b.id)

    # Spoofed salon_id in URL using the other salon's session cookie MUST be rejected.
    assert browser.get(f"/api/salons/{salon_a.id}/overview", headers={"X-Salon-Session": slot_b}).status_code in (401, 403)
    assert browser.get(f"/api/salons/{salon_b.id}/customers", headers={"X-Salon-Session": slot_a}).status_code in (401, 403)

    # CSRF protection is isolated per session: B's CSRF token cannot mutate A!
    bad_csrf = browser.patch(
        f"/api/salons/{salon_a.id}/settings",
        headers={"X-Salon-Session": slot_a, "X-CSRF-Token": csrf_b},
        json={"name": "Hijacked Name"},
    )
    assert bad_csrf.status_code in (401, 403)
    good_csrf = browser.patch(
        f"/api/salons/{salon_a.id}/settings",
        headers={"X-Salon-Session": slot_a, "X-CSRF-Token": csrf_a},
        json={"name": "Salon Alpha"},
    )
    assert good_csrf.status_code == 200

    # Independent token refresh: refresh A only, confirm B's session & old CSRF still work.
    ref_a = browser.post("/api/auth/refresh", headers={"X-Salon-Session": slot_a}, json={"session_slot": slot_a})
    assert ref_a.status_code == 200
    assert ref_a.get_json()["session_slot"] == slot_a
    new_csrf_a = ref_a.get_json()["csrf_token"]
    assert new_csrf_a != csrf_a
    assert browser.patch(
        f"/api/salons/{salon_b.id}/settings",
        headers={"X-Salon-Session": slot_b, "X-CSRF-Token": csrf_b},
        json={"name": "Salon Beta"},
    ).status_code == 200

    # Fetch 60-minute QRs for both salons via their respective slot cookies.
    qr_a = browser.get("/api/owner/display-qr", headers={"X-Salon-Session": slot_a}).get_json()
    qr_b = browser.get("/api/owner/display-qr", headers={"X-Salon-Session": slot_b}).get_json()
    assert qr_a["rotation_minutes"] == 60 and qr_b["rotation_minutes"] == 60
    qr_sid_a, tok_a = _parse_qr(qr_a["scan_url"])
    qr_sid_b, tok_b = _parse_qr(qr_b["scan_url"])
    assert qr_sid_a == str(salon_a.id) and qr_sid_b == str(salon_b.id)
    assert tok_a != tok_b

    # Customer joins Salon A, scans A (too-far rejected, valid stamped, repeat blocked by 20h cooldown),
    # then joins Salon B (same account, stays logged in!) and scans B.
    cust_client = app.test_client()
    cust_a_headers, _ = customer_headers(salon_a.id, name="Priya", email="priya@dual.test")

    # Swapped token (B token on A salon) rejected.
    bad_swap = cust_client.post(
        "/api/customer/scan",
        headers=cust_a_headers,
        json={"salon_id": str(salon_a.id), "qr_token": tok_b, "latitude": 17.4326, "longitude": 78.4071},
    )
    assert bad_swap.status_code in (400, 401, 403, 410)

    # Too far rejected.
    too_far = cust_client.post(
        "/api/customer/scan",
        headers=cust_a_headers,
        json={"salon_id": str(salon_a.id), "qr_token": tok_a, "latitude": 18.0000, "longitude": 79.0000},
    )
    assert too_far.status_code in (400, 403)

    # Valid scan at Salon A -> 1 stamp, Bronze badge.
    scan_a1 = cust_client.post(
        "/api/customer/scan",
        headers=cust_a_headers,
        json={"salon_id": str(salon_a.id), "qr_token": tok_a, "latitude": 17.4326, "longitude": 78.4071, "accuracy": 20},
    )
    assert scan_a1.status_code == 200, scan_a1.get_json()
    assert scan_a1.get_json()["stamps"] == 1
    assert scan_a1.get_json()["loyalty_badge"] == "Bronze"

    # Immediate second scan at Salon A -> blocked (no second stamp: 200 already_stamped OR 409 cooldown_active).
    scan_a2 = cust_client.post(
        "/api/customer/scan",
        headers=cust_a_headers,
        json={"salon_id": str(salon_a.id), "qr_token": tok_a, "latitude": 17.4326, "longitude": 78.4071, "accuracy": 20},
    )
    a2 = scan_a2.get_json()
    assert (scan_a2.status_code == 409 and a2.get("code") == "cooldown_active") or (
        scan_a2.status_code == 200 and a2.get("already_stamped") is True and a2.get("stamps") == 1
    ), a2

    # Join Salon B (stays logged in!) and scan Salon B QR.
    joined_b = cust_client.post(
        "/api/customer/auth/join-salon",
        headers=cust_a_headers,
        json={"salon_id": str(salon_b.id)},
    )
    assert joined_b.status_code == 201, joined_b.get_json()
    cust_b_headers = {"Authorization": f"Bearer {joined_b.get_json()['access_token']}"}
    scan_b1 = cust_client.post(
        "/api/customer/scan",
        headers=cust_b_headers,
        json={"salon_id": str(salon_b.id), "qr_token": tok_b, "latitude": 17.4500, "longitude": 78.4200, "accuracy": 20},
    )
    assert scan_b1.status_code == 200, scan_b1.get_json()
    assert scan_b1.get_json()["stamps"] == 1

    # Switching back to Salon A keeps the customer logged in with both cards intact.
    sw_a = cust_client.post(
        "/api/customer/auth/switch-salon",
        headers=cust_b_headers,
        json={"salon_id": str(salon_a.id)},
    )
    assert sw_a.status_code == 200 and sw_a.get_json()["salon_id"] == str(salon_a.id)
    my_salons = cust_client.get("/api/customer/my-salons", headers=cust_b_headers).get_json()["salons"]
    assert len(my_salons) == 2

    # Owner A sees ONLY Salon A's check-in & customer; Owner B sees ONLY Salon B's.
    ov_a = browser.get(f"/api/salons/{salon_a.id}/overview", headers={"X-Salon-Session": slot_a}).get_json()
    ov_b = browser.get(f"/api/salons/{salon_b.id}/overview", headers={"X-Salon-Session": slot_b}).get_json()
    assert ov_a["members"] == 1 and ov_a["visits"] == 1
    assert ov_b["members"] == 1 and ov_b["visits"] == 1
    ci_a = browser.get(f"/api/salons/{salon_a.id}/checkins", headers={"X-Salon-Session": slot_a}).get_json()["items"]
    ci_b = browser.get(f"/api/salons/{salon_b.id}/checkins", headers={"X-Salon-Session": slot_b}).get_json()["items"]
    assert len(ci_a) == 1 and len(ci_b) == 1
    assert ci_a[0]["member_code"] != ci_b[0]["member_code"]

    # Log out of Salon A ONLY -> A returns 401 on /me and /refresh, while B stays signed in!
    out_a = browser.post("/api/auth/logout", headers={"X-Salon-Session": slot_a}, json={"session_slot": slot_a})
    assert out_a.status_code == 200
    assert browser.get("/api/auth/me", headers={"X-Salon-Session": slot_a}).status_code == 401
    assert browser.post("/api/auth/refresh", headers={"X-Salon-Session": slot_a}, json={"session_slot": slot_a}).status_code == 401
    assert browser.get("/api/auth/me", headers={"X-Salon-Session": slot_b}).status_code == 200
    assert browser.get(f"/api/salons/{salon_b.id}/overview", headers={"X-Salon-Session": slot_b}).status_code == 200
    assert browser.post("/api/auth/refresh", headers={"X-Salon-Session": slot_b}, json={"session_slot": slot_b}).status_code == 200

    # Log back in to A, verify both appear again, then "Log out of all".
    la2 = browser.post("/api/auth/login", json={"email": "alpha@sessions.test", "password": "AlphaPassword123!"})
    assert la2.status_code == 200
    assert {s["slot"] for s in browser.get("/api/auth/sessions").get_json()["sessions"]} == {slot_a, slot_b}

    out_all = browser.post("/api/auth/logout", json={"all": True})
    assert out_all.status_code == 200 and out_all.get_json()["status"] == "logged_out_all"
    assert browser.get("/api/auth/sessions").get_json()["sessions"] == []
    assert browser.get("/api/auth/me", headers={"X-Salon-Session": slot_a}).status_code == 401
    assert browser.get("/api/auth/me", headers={"X-Salon-Session": slot_b}).status_code == 401
