"""Tests for location reliability, accuracy enforcement, privacy (no customer lat/lng stored), and per-salon scoping."""
from app.extensions import db
from app.geo import parse_accuracy, parse_coordinates
from app.models import Visit
from app.qr_service import ensure_daily_qr


def test_parse_coordinates_rejects_null_island_and_invalid_values():
    assert parse_coordinates(0, 0) is None
    assert parse_coordinates("0.0", "0.0") is None
    assert parse_coordinates(91, 78) is None
    assert parse_coordinates(17, 181) is None
    assert parse_coordinates(float("nan"), 78) is None
    assert parse_coordinates(17.4326, 78.4071) == (17.4326, 78.4071)


def test_parse_accuracy_validates_strictly():
    assert parse_accuracy(None) == (None, True)
    assert parse_accuracy("") == (None, True)
    assert parse_accuracy(25.5) == (25.5, True)
    assert parse_accuracy(-1) == (None, False)
    assert parse_accuracy("bad") == (None, False)
    assert parse_accuracy(float("inf")) == (None, False)
    assert parse_accuracy(True) == (None, False)


def test_scan_rejects_weak_and_invalid_accuracy_and_never_widens_radius(
    app, make_salon, make_staff, bearer_headers, customer_headers
):
    salon, _ = make_salon(name="Geo Salon", latitude=17.4326, longitude=78.4071, geofence_radius_meters=100)
    other_salon, _ = make_salon(name="Other Salon", latitude=17.5000, longitude=78.5000, geofence_radius_meters=100)
    make_staff("geo-owner@x.test", role="owner", salon=salon)
    make_staff("other-owner@x.test", role="owner", salon=other_salon)
    other_h = bearer_headers("other-owner@x.test")

    # Owner B cannot change Salon A's saved location.
    c = app.test_client()
    assert (
        c.patch(
            f"/api/salons/{salon.id}/settings",
            headers=other_h,
            json={"latitude": 17.4999, "longitude": 78.4999},
        ).status_code
        in (401, 403)
    )

    # Set up customer and active QR for Geo Salon.
    cust_h, cust = customer_headers(salon.id, name="Kiran", email="kiran@geo.test")
    with app.app_context():
        _, token = ensure_daily_qr(salon)

    # 1. Null Island (0, 0) rejected, no stamp, no visit.
    r0 = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token, "latitude": 0, "longitude": 0, "accuracy_meters": 10},
    )
    assert r0.status_code == 400 and r0.get_json()["code"] == "invalid_location"

    # 2. Invalid/negative accuracy rejected.
    r_bad_acc = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token, "latitude": 17.4326, "longitude": 78.4071, "accuracy_meters": -5},
    )
    assert r_bad_acc.status_code == 400 and r_bad_acc.get_json()["code"] == "invalid_accuracy"

    # 3. Weak GPS accuracy (>150 m) rejected even right on top of the salon.
    r_weak = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token, "latitude": 17.4326, "longitude": 78.4071, "accuracy_meters": 320},
    )
    assert r_weak.status_code == 400 and r_weak.get_json()["code"] == "weak_accuracy"
    assert r_weak.get_json()["accuracy_meters"] == 320.0

    # 4. Large valid accuracy (120 m <= 150 m) must NOT widen a 100 m radius.
    # ~0.0014 deg lat is ~155 m north of salon.
    r_far = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token, "latitude": 17.4340, "longitude": 78.4071, "accuracy_meters": 120},
    )
    assert r_far.status_code == 403 and r_far.get_json()["code"] == "out_of_range"
    assert r_far.get_json()["radius_meters"] == 100
    assert r_far.get_json()["distance_meters"] > 100

    # None of the failed checks created a visit, stamp, or cooldown.
    with app.app_context():
        assert Visit.query.filter_by(salon_id=salon.id, customer_id=cust["id"]).count() == 0

    # 5. Valid fresh scan immediately afterward succeeds AND does NOT store customer lat/lng!
    r_ok = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token, "latitude": 17.4326, "longitude": 78.4071, "accuracy_meters": 18},
    )
    assert r_ok.status_code == 200, r_ok.get_json()
    assert r_ok.get_json()["stamps"] == 1
    with app.app_context():
        v = Visit.query.filter_by(salon_id=salon.id, customer_id=cust["id"]).one()
        assert v.latitude is None and v.longitude is None
        assert v.accuracy_meters == 18.0
        assert v.distance_meters is not None and v.distance_meters < 5


def test_salon_location_not_set_adds_no_stamp_or_cooldown(app, make_salon, customer_headers):
    salon, _ = make_salon(name="Unset Salon", latitude=None, longitude=None)
    cust_h, cust = customer_headers(salon.id, name="Dev", email="dev@unset.test")
    with app.app_context():
        _, token = ensure_daily_qr(salon)

    c = app.test_client()
    r = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token, "latitude": 17.4326, "longitude": 78.4071, "accuracy_meters": 12},
    )
    assert r.status_code == 409 and r.get_json()["code"] == "salon_location_not_set"
    with app.app_context():
        assert Visit.query.filter_by(salon_id=salon.id, customer_id=cust["id"]).count() == 0
        db.session.rollback()
