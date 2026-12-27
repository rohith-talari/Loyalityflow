from app.google_review import fallback_google_review_url, validate_google_review_url


def test_validate_google_review_url_accepts_google_https_links():
    for url in (
        "https://g.page/r/Cd123456789/review",
        "https://maps.app.goo.gl/abc123",
        "https://www.google.com/maps/place/Trend+Salon",
        "https://www.google.co.in/maps/place/Trend+Salon",
        "https://search.google.com/local/writereview?placeid=ChIJ123",
    ):
        cleaned, err = validate_google_review_url(url)
        assert err is None
        assert cleaned == url
    assert validate_google_review_url("   ") == (None, None)


def test_validate_google_review_url_rejects_unsafe_or_non_google_links():
    for bad in (
        "http://g.page/r/test/review",
        "javascript:alert(1)",
        "https://evil.example.com/review",
        "https://user:pass@g.page/r/test/review",
        "https://google.com.evil.example/review",
    ):
        cleaned, err = validate_google_review_url(bad)
        assert cleaned is None
        assert err is not None


def test_fallback_google_review_url_encodes_salon_name_and_address():
    url = fallback_google_review_url("Trend Salon", "MG Road, Bengaluru")
    assert url is not None
    assert url.startswith("https://www.google.com/maps/search/?api=1&query=")
    assert "Trend+Salon" in url
    assert "MG+Road" in url


def test_owner_sets_review_link_and_customer_receives_it(client, make_salon, make_staff, bearer_headers, customer_headers):
    from app.extensions import db
    import sqlalchemy as sa

    salon, *_ = make_salon(name="Trend Studio")
    other_salon, *_ = make_salon(name="Other Studio")
    make_staff("owner@trend.test", salon=salon, role="owner")
    owner_hdr = bearer_headers("owner@trend.test")

    # Ensure column exists in test DB (SQLite creates from current models or migration 0011).
    try:
        db.session.execute(sa.text("ALTER TABLE salons ADD COLUMN google_review_url VARCHAR(500)"))
        db.session.commit()
    except Exception:
        db.session.rollback()

    bad = client.patch(
        f"/api/salons/{salon.id}/settings",
        headers=owner_hdr,
        json={"google_review_url": "https://evil.example/phish"},
    )
    assert bad.status_code == 400

    review_url = "https://g.page/r/TrendStudio/review"
    ok = client.patch(
        f"/api/salons/{salon.id}/settings",
        headers=owner_hdr,
        json={"google_review_url": review_url},
    )
    assert ok.status_code == 200

    got = client.get(f"/api/salons/{salon.id}/settings", headers=owner_hdr).get_json()
    assert got["salon"]["google_review_url"] == review_url
    assert got["salon"]["google_review_supported"] is True

    # Owner cannot edit another salon's review URL.
    cross = client.patch(
        f"/api/salons/{other_salon.id}/settings",
        headers=owner_hdr,
        json={"google_review_url": "https://g.page/r/Hijack/review"},
    )
    assert cross.status_code in (401, 403)

    # Customer at salon receives direct URL on card and badges endpoints.
    client.delete_cookie("lf_access")
    c_hdr, _ = customer_headers(salon.id, name="Priya", email="priya@test.local")
    card = client.get("/api/customer/card", headers=c_hdr).get_json()
    assert card["google_review_url"] == review_url
    assert card["google_review_direct"] is True

    badges = client.get("/api/customer/badges", headers=c_hdr).get_json()
    assert badges["google_review_url"] == review_url
    assert badges["google_review_direct"] is True
    assert badges["salon"] == "Trend Studio"


def test_fallback_review_url_returned_when_column_absent_or_unset(client, make_salon, customer_headers):
    salon, *_ = make_salon(name="Fallback Salon")
    c_hdr, _ = customer_headers(salon.id, name="Riya", email="riya@test.local")
    card = client.get("/api/customer/card", headers=c_hdr).get_json()
    assert card["google_review_direct"] is False
    assert "Fallback+Salon" in card["google_review_url"]
    badges = client.get("/api/customer/badges", headers=c_hdr).get_json()
    assert badges["google_review_direct"] is False
    assert "Fallback+Salon" in badges["google_review_url"]
