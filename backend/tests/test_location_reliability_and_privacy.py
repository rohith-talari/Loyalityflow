"""Tests verifying scans work without customer location and never store customer lat/lng."""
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


def test_scan_works_without_customer_location_and_never_stores_coords(
    app, make_salon, make_staff, bearer_headers, customer_headers
):
    salon, _ = make_salon(name="No-Geo Salon", latitude=None, longitude=None)
    other_salon, _ = make_salon(name="Other Salon", latitude=17.5000, longitude=78.5000)
    make_staff("geo-owner@x.test", role="owner", salon=salon)
    make_staff("other-owner@x.test", role="owner", salon=other_salon)
    other_h = bearer_headers("other-owner@x.test")

    c = app.test_client()
    # Owner B still cannot edit Salon A's settings.
    assert (
        c.patch(
            f"/api/salons/{salon.id}/settings",
            headers=other_h,
            json={"latitude": 17.4999, "longitude": 78.4999},
        ).status_code
        in (401, 403)
    )

    cust_h, cust = customer_headers(salon.id, name="Kiran", email="kiran@nogeo.test")
    with app.app_context():
        _, token = ensure_daily_qr(salon)

    # Valid scan succeeds with NO latitude/longitude/accuracy and even when salon GPS is unset.
    r_ok = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token},
    )
    assert r_ok.status_code == 200, r_ok.get_json()
    assert r_ok.get_json()["stamps"] == 1
    with app.app_context():
        v = Visit.query.filter_by(salon_id=salon.id, customer_id=cust["id"]).one()
        assert v.latitude is None and v.longitude is None
        assert v.distance_meters is None

    # Repeat scan immediately returns idempotent already_stamped=True without adding a second stamp.
    r_rep = c.post(
        "/api/customer/scan",
        headers=cust_h,
        json={"salon_id": str(salon.id), "qr_token": token},
    )
    assert r_rep.status_code == 200
    assert r_rep.get_json()["already_stamped"] is True
    assert r_rep.get_json()["stamps"] == 1
