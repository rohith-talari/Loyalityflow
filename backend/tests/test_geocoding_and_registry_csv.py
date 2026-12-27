"""Tests for backend address geocoding (exact/approx/fallback) and host-only persisted CSV registry."""
import csv
import io
import uuid
from unittest.mock import patch

from app.extensions import db
from app.geocoding import geocode_address
from app.models import Salon, SalonRegistryExport, Staff, StaffCredential
from app.security import hash_password


def _make_admin(client, email="host@platform.test", password="HostPassword123!"):
    admin = Staff(salon_id=None, email=email, full_name="Host Admin", role="platform_admin", is_active=True)
    db.session.add(admin)
    db.session.flush()
    db.session.add(
        StaffCredential(staff_id=admin.id, salon_id=None, email=email, password_hash=hash_password(password))
    )
    db.session.commit()
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.get_json()['access_token']}"}


def test_geocode_exact_and_approx_fallback(app):
    with app.app_context():
        app.config["GEOCODING_ENABLED"] = True
        # Exact Nominatim hit
        with patch(
            "app.geocoding._fetch_json",
            return_value=[{"lat": "12.9716", "lon": "77.5946", "place_rank": 30, "addresstype": "building", "display_name": "MG Rd"}],
        ):
            hit = geocode_address("12 MG Road, Bengaluru, India")
            assert hit and hit["precision"] == "exact"
            assert hit["provider"] == "nominatim"
            assert abs(hit["latitude"] - 12.9716) < 1e-5

        # Full query misses -> fallback query matches as approx
        calls = []

        def fake_fetch(url, timeout=6.0):
            calls.append(url)
            if "nominatim" in url and "Flat+99" in url:
                return []
            if "nominatim" in url:
                return [{"lat": "13.0827", "lon": "80.2707", "place_rank": 16, "addresstype": "city", "display_name": "Chennai"}]
            return {}

        with patch("app.geocoding._fetch_json", side_effect=fake_fetch):
            hit = geocode_address("Flat 99, Unknown Lane, Chennai, India")
            assert hit and hit["precision"] == "approx"
            assert hit["provider"] == "nominatim"
            assert len(calls) >= 2

        # Nominatim fails -> Photon fallback
        def photon_only(url, timeout=6.0):
            if "nominatim" in url:
                raise RuntimeError("timeout")
            return {
                "features": [
                    {
                        "geometry": {"coordinates": [78.4867, 17.3850]},
                        "properties": {"type": "city", "name": "Hyderabad", "country": "India"},
                    }
                ]
            }

        with patch("app.geocoding._fetch_json", side_effect=photon_only):
            hit = geocode_address("Banjara Hills, Hyderabad, India")
            assert hit and hit["provider"] == "photon"
            assert hit["precision"] == "approx"
            assert abs(hit["latitude"] - 17.3850) < 1e-5


def test_register_auto_geocodes_updates_db_csv_and_restricts_to_host(app, client):
    # Register salon without client coordinates (including a formula-like name to verify CSV injection safety)
    with patch(
        "app.geocoding.geocode_address",
        return_value={
            "latitude": 17.4401,
            "longitude": 78.3489,
            "precision": "approx",
            "provider": "photon",
            "display_name": "Gachibowli, Hyderabad",
        },
    ), patch("app.auth.send_otp_email", return_value=True):
        reg = client.post(
            "/api/auth/register",
            json={
                "salon_name": "=HYPERLINK(\"http://bad\") Glow",
                "address": "Plot 4, Gachibowli, Hyderabad",
                "full_name": "Riya",
                "timezone": "Asia/Kolkata",
                "email": "riya@glow.test",
                "password": "StrongPassword123!",
            },
        )
    assert reg.status_code == 201, reg.get_json()
    reg_body = reg.get_json()
    assert reg_body["location_detected"] is True
    assert reg_body["location_precision"] == "approx"
    assert reg_body["salon_name"] == '=HYPERLINK("http://bad") Glow'

    # Salon owner MUST NOT be able to download host CSV (403)
    owner_h = {"Authorization": f"Bearer {reg_body['access_token']}"}
    assert client.get("/api/admin/salons/registry-csv", headers=owner_h).status_code == 403

    # Unauthenticated request rejected (403/401)
    client.delete_cookie(f"lf_access_{reg_body['session_slot']}")
    assert client.get("/api/admin/salons/registry-csv").status_code in (401, 403)

    # Snapshot persisted in DB table salon_registry_exports
    snap_row = db.session.get(SalonRegistryExport, "registered_salons")
    assert snap_row is not None
    assert snap_row.row_count == 1
    assert "riya@glow.test" in snap_row.csv_content
    assert "StrongPassword123!" not in snap_row.csv_content

    # Settings address update triggers automatic re-geocoding and refreshes DB CSV
    with patch(
        "app.geocoding.geocode_address",
        return_value={
            "latitude": 17.4483,
            "longitude": 78.3915,
            "precision": "exact",
            "provider": "nominatim",
            "display_name": "Madhapur, Hyderabad",
        },
    ):
        upd = client.patch(
            f"/api/salons/{reg_body['salon_id']}/settings",
            headers=owner_h,
            json={"name": "Glow Studio", "address": "100ft Rd, Madhapur, Hyderabad"},
        )
    assert upd.status_code == 200
    assert upd.get_json()["location_precision"] == "exact"

    salon = db.session.get(Salon, uuid.UUID(reg_body["salon_id"]))
    assert abs(salon.latitude - 17.4483) < 1e-5

    # Host (platform_admin) downloads live DB CSV and sees updated name, formula neutralization verified on earlier step
    admin_h = _make_admin(client)
    meta = client.get("/api/admin/salons/registry-csv?format=json", headers=admin_h)
    assert meta.status_code == 200
    assert meta.get_json()["row_count"] == 1

    csv_resp = client.get("/api/admin/salons/registry-csv", headers=admin_h)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["Content-Type"]
    assert "registered_salons.csv" in csv_resp.headers["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(csv_resp.get_data(as_text=True))))
    assert len(rows) == 1
    assert rows[0]["salon_name"] == "Glow Studio"
    assert rows[0]["owner_email"] == "riya@glow.test"
    assert rows[0]["latitude"] == "17.448300"
    assert rows[0]["longitude"] == "78.391500"
    assert "password" not in rows[0]


def test_csv_formula_injection_is_neutralized(app, client):
    with patch("app.geocoding.geocode_address", return_value=None), patch(
        "app.auth.send_otp_email", return_value=True
    ):
        reg = client.post(
            "/api/auth/register",
            json={
                "salon_name": "=CMD|' /C calc'!A0",
                "address": "1 Main St, Nowhere",
                "email": "evil@salon.test",
                "password": "StrongPassword123!",
            },
        )
    assert reg.status_code == 201
    # Signup still succeeds even when geocoder returns None
    assert reg.get_json()["location_detected"] is False
    admin_h = _make_admin(client)
    csv_text = client.get("/api/admin/salons/registry-csv?refresh=1", headers=admin_h).get_data(as_text=True)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows[0]["salon_name"].startswith("'=CMD")
