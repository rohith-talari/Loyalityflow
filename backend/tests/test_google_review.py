import io
import json
from unittest.mock import patch
import sqlalchemy as sa
from app.google_review import validate_google_review_url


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


def test_reverse_geocode_validates_bounds_and_returns_address(client):
    assert client.get("/api/public/reverse-geocode?lat=999&lng=77").status_code == 400
    assert client.get("/api/public/reverse-geocode?lat=bad&lng=77").status_code == 400

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_body = json.dumps({"display_name": "12 MG Road, Indiranagar, Bengaluru"}).encode("utf-8")
    with patch("urllib.request.urlopen", return_value=_FakeResp(fake_body)):
        res = client.get("/api/public/reverse-geocode?lat=12.9716&lng=77.5946")
    assert res.status_code == 200
    assert res.get_json()["address"] == "12 MG Road, Indiranagar, Bengaluru"


def _ensure_review_schema(db):
    try:
        db.session.execute(sa.text("ALTER TABLE salons ADD COLUMN google_review_url VARCHAR(500)"))
        db.session.commit()
    except Exception:
        db.session.rollback()
    db.session.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS salon_google_reviews (
                id VARCHAR(36) PRIMARY KEY,
                salon_id VARCHAR(36) NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
                customer_id VARCHAR(36) NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                reviewer_name VARCHAR(120) NOT NULL,
                status VARCHAR(16) NOT NULL DEFAULT 'pending',
                stamps_awarded INTEGER NOT NULL DEFAULT 0,
                submitted_at DATETIME NOT NULL,
                reviewed_at DATETIME,
                reviewed_by_staff_id VARCHAR(36) REFERENCES staff(id) ON DELETE SET NULL,
                UNIQUE (salon_id, customer_id),
                CHECK (status IN ('pending', 'approved', 'rejected')),
                CHECK (stamps_awarded >= 0 AND stamps_awarded <= 1)
            )
            """
        )
    )
    db.session.commit()


def test_review_only_prompted_when_owner_sets_url(client, make_salon, customer_headers):
    salon, *_ = make_salon(name="Unconfigured Salon")
    c_hdr, _ = customer_headers(salon.id, name="Riya", email="riya@test.local")
    card = client.get("/api/customer/card", headers=c_hdr).get_json()
    assert card["google_review_url"] is None
    assert card["google_review_direct"] is False
    badges = client.get("/api/customer/badges", headers=c_hdr).get_json()
    assert badges["google_review_url"] is None
    assert badges["google_review_direct"] is False


def test_one_time_review_claim_and_quarter_badge_approval(client, make_salon, make_staff, bearer_headers, customer_headers):
    from app.extensions import db
    from app.models import SalonGoogleReviewClick

    salon, *_ = make_salon(name="Trend Studio")
    other_salon, *_ = make_salon(name="Other Studio")
    make_staff("owner@trend.test", salon=salon, role="owner")
    make_staff("owner@other.test", salon=other_salon, role="owner")
    _ensure_review_schema(db)

    owner_hdr = bearer_headers("owner@trend.test")
    assert (
        client.patch(
            f"/api/salons/{salon.id}/settings",
            headers=owner_hdr,
            json={"google_review_url": "https://evil.example/phish"},
        ).status_code
        == 400
    )
    review_url = "https://g.page/r/TrendStudio/review"
    assert (
        client.patch(
            f"/api/salons/{salon.id}/settings",
            headers=owner_hdr,
            json={"google_review_url": review_url},
        ).status_code
        == 200
    )

    # Customer sees direct Google review link on card; claiming a reward is strictly disabled (Google policy).
    c_hdr, _ = customer_headers(salon.id, name="Priya", email="priya@test.local")
    card = client.get("/api/customer/card", headers=c_hdr).get_json()
    assert card["google_review_url"] == review_url
    assert card["google_review_direct"] is True

    claim = client.post("/api/customer/reviews/claim", headers=c_hdr, json={"reviewer_name": "Priya G."})
    assert claim.status_code == 410 and claim.get_json()["code"] == "review_rewards_disabled"

    # Cross-salon owner cannot read Salon A review click counts.
    other_hdr = bearer_headers("owner@other.test")
    assert client.get(f"/api/salons/{salon.id}/reviews", headers=other_hdr).status_code in (401, 403)

    # Voluntary click is recorded with zero stamps awarded.
    clk = client.post("/api/customer/reviews/click", headers=c_hdr, json={})
    assert clk.status_code == 201 and clk.get_json()["recorded"] is True
    assert SalonGoogleReviewClick.query.filter_by(salon_id=salon.id).count() == 1

    owner_listing = client.get(f"/api/salons/{salon.id}/reviews", headers=owner_hdr).get_json()
    assert owner_listing["incentives_enabled"] is False
    assert owner_listing["click_count"] == 1
    assert owner_listing["items"] == []

    c_card = client.get("/api/customer/card", headers=c_hdr).get_json()
    assert c_card["stamps"] == 0 and c_card["lifetime_stamps"] == 0


def test_rejected_review_awards_zero_stamps_and_blocks_reclaim(client, make_salon, make_staff, bearer_headers, customer_headers):
    import uuid
    from app.extensions import db

    salon, *_ = make_salon(name="Reject Studio")
    make_staff("owner@reject.test", salon=salon, role="owner")
    _ensure_review_schema(db)

    owner_hdr = bearer_headers("owner@reject.test")
    client.patch(
        f"/api/salons/{salon.id}/settings",
        headers=owner_hdr,
        json={"google_review_url": "https://g.page/r/RejectStudio/review"},
    )

    c_hdr, _ = customer_headers(salon.id, name="Reviewer", email="reviewer@test.local")
    assert client.post("/api/customer/reviews/claim", headers=c_hdr, json={"reviewer_name": "Test"}).status_code == 410
    assert client.post(f"/api/salons/{salon.id}/reviews/{uuid.uuid4()}/approve", headers=owner_hdr).status_code == 410
    assert client.post(f"/api/salons/{salon.id}/reviews/{uuid.uuid4()}/reject", headers=owner_hdr).status_code == 410

    card = client.get("/api/customer/card", headers=c_hdr).get_json()
    assert card["stamps"] == 0
