"""Tests for optional staff & service tracking: off/on, preselect/staff CRUD, queue, timeout, skip, lock-once-saved, snapshots, void exclusion, and two-salon separation."""
from datetime import timedelta

import pytest

from app.extensions import db
from app.loyalty_service import scan_to_stamp_atomic, void_stamp_atomic
from app.models import (
    AuditLog,
    ImmutableRecordError,
    SalonService,
    ServiceStaff,
    Staff,
    Visit,
    VisitService,
    utcnow,
)
from app.qr_service import ensure_daily_qr


def _setup_salon_owner(client, make_salon, make_staff, bearer_headers, name, email):
    salon, _ = make_salon(name=name, cooldown_hours=0, latitude=12.9716, longitude=77.5946, geofence_radius_meters=200)
    owner = make_staff(email, role="owner", salon=salon)
    headers = bearer_headers(email)
    return salon, owner, headers


def _scan(salon, customer):
    import uuid
    from app.models import Customer

    cust_obj = db.session.get(Customer, uuid.UUID(customer["customer_id"])) if isinstance(customer, dict) else customer
    _, raw_qr = ensure_daily_qr(salon)
    body, status = scan_to_stamp_atomic(
        salon=salon,
        customer=cust_obj,
        qr_token=raw_qr,
        latitude=12.9716,
        longitude=77.5946,
        accuracy_meters=10.0,
    )
    assert status in (200, 201), body
    visit = db.session.get(Visit, uuid.UUID(body["visit_id"]))
    return visit


def test_tracking_off_by_default_and_old_visits_ignored_when_enabled(
    app, client, make_salon, make_staff, bearer_headers, join_customer
):
    salon, _, headers = _setup_salon_owner(client, make_salon, make_staff, bearer_headers, "Glow Salon", "glow@test.local")
    cust = join_customer(salon.id, name="Asha", email="asha@test.local")

    st = client.get(f"/api/salons/{salon.id}/settings", headers=headers)
    assert st.status_code == 200
    assert st.get_json()["salon"]["track_staff_services"] is False

    # Scan while OFF -> automatic stamp, not tracked
    old_visit = _scan(salon, cust)
    assert old_visit.status == "stamped"
    assert old_visit.tracking_enabled_at_visit is False
    assert old_visit.details_status == "not_tracked"

    q_off = client.get(f"/api/salons/{salon.id}/tracking/queue", headers=headers)
    assert q_off.status_code == 200
    assert q_off.get_json()["enabled"] is False
    assert q_off.get_json()["active_popup_queue"] == []

    # Turn tracking ON -> old visit must NOT appear in popup queue or pending details
    upd = client.patch(f"/api/salons/{salon.id}/settings", headers=headers, json={"track_staff_services": True})
    assert upd.status_code == 200

    q_on = client.get(f"/api/salons/{salon.id}/tracking/queue", headers=headers)
    assert q_on.status_code == 200
    assert q_on.get_json()["enabled"] is True
    assert q_on.get_json()["active_popup_queue"] == []
    assert q_on.get_json()["pending_count"] == 0

    pend = client.get(f"/api/salons/{salon.id}/tracking/pending", headers=headers)
    assert pend.status_code == 200
    assert pend.get_json()["items"] == []


def test_service_staff_separate_from_login_accounts_rename_and_deactivate(
    app, client, make_salon, make_staff, bearer_headers
):
    salon, _, headers = _setup_salon_owner(client, make_salon, make_staff, bearer_headers, "Trim Hub", "trim@test.local")
    login_count_before = Staff.query.filter_by(salon_id=salon.id).count()

    # Name required
    bad = client.post(f"/api/salons/{salon.id}/service-staff", headers=headers, json={"name": "   "})
    assert bad.status_code == 400

    # Solo owner adds themselves without phone or login
    c1 = client.post(f"/api/salons/{salon.id}/service-staff", headers=headers, json={"name": "Meera"})
    assert c1.status_code == 201
    s1 = c1.get_json()
    assert s1["name"] == "Meera" and s1["phone"] == "" and s1["is_active"] is True

    # Add second staff with phone
    c2 = client.post(f"/api/salons/{salon.id}/service-staff", headers=headers, json={"name": "Rohan", "phone": "9999900001"})
    assert c2.status_code == 201
    s2 = c2.get_json()

    # Login accounts table untouched
    assert Staff.query.filter_by(salon_id=salon.id).count() == login_count_before

    # Rename & deactivate
    ren = client.patch(f"/api/salons/{salon.id}/service-staff/{s2['id']}", headers=headers, json={"name": "Rohan K"})
    assert ren.status_code == 200 and ren.get_json()["name"] == "Rohan K"
    deact = client.patch(f"/api/salons/{salon.id}/service-staff/{s2['id']}", headers=headers, json={"is_active": False})
    assert deact.status_code == 200 and deact.get_json()["is_active"] is False

    lst = client.get(f"/api/salons/{salon.id}/service-staff", headers=headers).get_json()
    assert lst["active_count"] == 1
    assert len(lst["items"]) == 2


def test_queue_skip_timeout_double_tap_lock_snapshot_and_void_exclusion(
    app, client, make_salon, make_staff, bearer_headers, join_customer
):
    salon, owner, headers = _setup_salon_owner(client, make_salon, make_staff, bearer_headers, "Aura Studio", "aura@test.local")
    client.patch(f"/api/salons/{salon.id}/settings", headers=headers, json={"track_staff_services": True})

    svc_cut = SalonService(salon_id=salon.id, name="Haircut", category="Haircuts & Styling", price_minor=35000, duration_minutes=30, is_active=True)
    svc_beard = SalonService(salon_id=salon.id, name="Beard Trim", category="Beard/Grooming", price_minor=15000, duration_minutes=15, is_active=True)
    db.session.add_all([svc_cut, svc_beard])
    db.session.commit()

    stf_a = client.post(f"/api/salons/{salon.id}/service-staff", headers=headers, json={"name": "Asha"}).get_json()
    stf_b = client.post(f"/api/salons/{salon.id}/service-staff", headers=headers, json={"name": "Vikram"}).get_json()

    c1 = join_customer(salon.id, name="Customer One", email="c1@test.local")
    c2 = join_customer(salon.id, name="Customer Two", email="c2@test.local")
    c3 = join_customer(salon.id, name="Customer Three", email="c3@test.local")

    # Two scans together -> FIFO queue
    v1 = _scan(salon, c1)
    v2 = _scan(salon, c2)
    q1 = client.get(f"/api/salons/{salon.id}/tracking/queue", headers=headers).get_json()
    assert [x["visit_id"] for x in q1["active_popup_queue"]] == [str(v1.id), str(v2.id)]
    assert q1["active_popup_queue"][0]["seconds_remaining"] > 240
    expires_before_refresh = q1["active_popup_queue"][0]["details_expires_at"]

    # Refresh returns exact same server-based details_expires_at
    q2 = client.get(f"/api/salons/{salon.id}/tracking/queue", headers=headers).get_json()
    assert q2["active_popup_queue"][0]["details_expires_at"] == expires_before_refresh

    # Double-tap save on v1 with SAME Idempotency-Key -> 200 both times, no duplicate VisitService rows
    payload = {
        "items": [
            {"service_id": str(svc_cut.id), "service_staff_id": stf_a["id"]},
            {"service_id": str(svc_beard.id), "service_staff_id": stf_b["id"]},
        ]
    }
    idem = {"Idempotency-Key": "save-v1-key-0001"}
    r1 = client.put(f"/api/salons/{salon.id}/visits/{v1.id}/details", headers={**headers, **idem}, json=payload)
    r2 = client.put(f"/api/salons/{salon.id}/visits/{v1.id}/details", headers={**headers, **idem}, json=payload)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.get_json()["listed_value_minor"] == 50000
    assert r1.get_json()["details_locked"] is True
    assert VisitService.query.filter_by(visit_id=v1.id).count() == 2

    # Once saved, ANY edit / new save / skip / legacy service PATCH is refused with 409 details_locked
    r_edit = client.put(
        f"/api/salons/{salon.id}/visits/{v1.id}/details",
        headers={**headers, "Idempotency-Key": "edit-v1-key-0002"},
        json={"items": [{"service_id": str(svc_beard.id), "service_staff_id": stf_a["id"]}]},
    )
    assert r_edit.status_code == 409 and r_edit.get_json()["code"] == "details_locked"

    r_skip_locked = client.post(f"/api/salons/{salon.id}/visits/{v1.id}/details/skip", headers=headers, json={})
    assert r_skip_locked.status_code == 409 and r_skip_locked.get_json()["code"] == "details_locked"

    r_legacy = client.patch(
        f"/api/salons/{salon.id}/checkins/{v1.id}/service",
        headers=headers,
        json={"service_id": str(svc_beard.id)},
    )
    assert r_legacy.status_code == 409 and r_legacy.get_json()["code"] == "details_locked"

    # ORM immutability guard on VisitService
    vs_row = VisitService.query.filter_by(visit_id=v1.id).first()
    vs_row.price_minor_snapshot = 99999
    with pytest.raises(ImmutableRecordError):
        db.session.flush()
    db.session.rollback()

    # Audit log written
    assert AuditLog.query.filter_by(salon_id=salon.id, event_type="visit.details_saved", entity_id=v1.id).count() == 1

    # Skip v2 -> moves out of popup queue into Pending details, can still be entered ONCE later
    sk = client.post(f"/api/salons/{salon.id}/visits/{v2.id}/details/skip", headers=headers, json={})
    assert sk.status_code == 200 and sk.get_json()["details_status"] == "skipped"
    pend = client.get(f"/api/salons/{salon.id}/tracking/pending", headers=headers).get_json()
    assert str(v2.id) in [x["visit_id"] for x in pend["items"]]

    # Simulate 5-minute timeout on v3 -> moves automatically to Pending details
    v3 = _scan(salon, c3)
    v3.stamped_at = utcnow() - timedelta(seconds=305)
    db.session.commit()
    q3 = client.get(f"/api/salons/{salon.id}/tracking/queue", headers=headers).get_json()
    assert q3["active_popup_queue"] == []
    assert q3["pending_count"] == 2  # v2 skipped + v3 timed out

    # Complete skipped v2 later -> locks permanently
    complete_v2 = client.put(
        f"/api/salons/{salon.id}/visits/{v2.id}/details",
        headers=headers,
        json={"items": [{"service_id": str(svc_cut.id), "service_staff_id": stf_a["id"]}]},
    )
    assert complete_v2.status_code == 200 and complete_v2.get_json()["details_locked"] is True

    # Edit menu price/name AND deactivate + rename staff Asha -> history & report keep old snapshots
    client.patch(f"/api/salons/{salon.id}/services/{svc_cut.id}", headers=headers, json={"name": "Classic Cut", "price_minor": 60000})
    client.patch(f"/api/salons/{salon.id}/service-staff/{stf_a['id']}", headers=headers, json={"name": "Asha Renamed", "is_active": False})

    hist = client.get(f"/api/salons/{salon.id}/tracking/history", headers=headers).get_json()
    v1_hist = next(x for x in hist["items"] if x["visit_id"] == str(v1.id))
    assert v1_hist["details_locked"] is True
    assert v1_hist["listed_value_minor"] == 50000
    assert v1_hist["services"][0]["service_name"] == "Haircut"
    assert v1_hist["services"][0]["price_minor"] == 35000
    assert v1_hist["services"][0]["staff_name"] == "Asha"

    rep = client.get(f"/api/salons/{salon.id}/tracking/report", headers=headers).get_json()
    assert rep["value_label"] == "Listed service value"
    assert "not payment received" in rep["value_note"].lower()
    assert rep["totals"]["visits_count"] == 2
    assert rep["totals"]["services_count"] == 3
    assert rep["totals"]["listed_value_minor"] == 85000  # v1 (500) + v2 (350)
    asha_rep = next(x for x in rep["by_staff"] if x["staff_name"] == "Asha")
    assert asha_rep["is_active"] is False and asha_rep["listed_value_minor"] == 70000

    # Void v1 -> excluded from report totals and Pending/Queue, while snapshot stays in history marked voided
    void_stamp_atomic(salon=salon, staff=owner, visit_id=v1.id, reason="Duplicate test scan")
    rep_after = client.get(f"/api/salons/{salon.id}/tracking/report", headers=headers).get_json()
    assert rep_after["totals"]["visits_count"] == 1
    assert rep_after["totals"]["services_count"] == 1
    assert rep_after["totals"]["listed_value_minor"] == 35000  # Only v2 remains

    hist_after = client.get(f"/api/salons/{salon.id}/tracking/history", headers=headers).get_json()
    v1_void = next(x for x in hist_after["items"] if x["visit_id"] == str(v1.id))
    assert v1_void["visit_status"] == "voided"
    assert v1_void["included_in_reports"] is False
    assert v1_void["listed_value_minor"] == 50000


def test_two_salon_tracking_isolation(app, client, make_salon, make_staff, bearer_headers, join_customer):
    salon_a, _, h_a = _setup_salon_owner(client, make_salon, make_staff, bearer_headers, "Salon One", "s1@test.local")
    salon_b, _, h_b = _setup_salon_owner(client, make_salon, make_staff, bearer_headers, "Salon Two", "s2@test.local")
    client.patch(f"/api/salons/{salon_a.id}/settings", headers=h_a, json={"track_staff_services": True})
    client.patch(f"/api/salons/{salon_b.id}/settings", headers=h_b, json={"track_staff_services": True})

    svc_a = SalonService(salon_id=salon_a.id, name="A Cut", category="Haircuts & Styling", price_minor=20000, is_active=True)
    svc_b = SalonService(salon_id=salon_b.id, name="B Spa", category="Facials & Cleanup", price_minor=90000, is_active=True)
    db.session.add_all([svc_a, svc_b])
    db.session.commit()

    stf_a = client.post(f"/api/salons/{salon_a.id}/service-staff", headers=h_a, json={"name": "Staff A"}).get_json()
    stf_b = client.post(f"/api/salons/{salon_b.id}/service-staff", headers=h_b, json={"name": "Staff B"}).get_json()

    cust_b = join_customer(salon_b.id, name="Bob B", email="bobb@test.local")
    visit_b = _scan(salon_b, cust_b)

    # Salon A cannot read Salon B's staff, queue, pending, history, or report
    assert client.get(f"/api/salons/{salon_b.id}/service-staff", headers=h_a).status_code == 403
    assert client.get(f"/api/salons/{salon_b.id}/tracking/queue", headers=h_a).status_code == 403
    assert client.get(f"/api/salons/{salon_b.id}/tracking/pending", headers=h_a).status_code == 403
    assert client.get(f"/api/salons/{salon_b.id}/tracking/history", headers=h_a).status_code == 403
    assert client.get(f"/api/salons/{salon_b.id}/tracking/report", headers=h_a).status_code == 403

    # Salon A cannot assign its own staff/service onto Salon B's visit
    cross_save = client.put(
        f"/api/salons/{salon_b.id}/visits/{visit_b.id}/details",
        headers=h_a,
        json={"items": [{"service_id": str(svc_a.id), "service_staff_id": stf_a["id"]}]},
    )
    assert cross_save.status_code == 403

    # Salon B cannot use Salon A's service or staff on Salon B's visit
    bad_svc = client.put(
        f"/api/salons/{salon_b.id}/visits/{visit_b.id}/details",
        headers=h_b,
        json={"items": [{"service_id": str(svc_a.id), "service_staff_id": stf_b["id"]}]},
    )
    assert bad_svc.status_code == 400 and bad_svc.get_json()["code"] == "invalid_service"

    bad_stf = client.put(
        f"/api/salons/{salon_b.id}/visits/{visit_b.id}/details",
        headers=h_b,
        json={"items": [{"service_id": str(svc_b.id), "service_staff_id": stf_a["id"]}]},
    )
    assert bad_stf.status_code == 400 and bad_stf.get_json()["code"] == "invalid_service_staff"

    # Cross-salon CSV export blocked
    assert client.get(f"/api/salons/{salon_b.id}/tracking/export.csv", headers=h_a).status_code == 403


def test_export_visit_logs_csv_safe_filtered_and_void_marked(
    app, client, make_salon, make_staff, bearer_headers, join_customer
):
    salon, owner, headers = _setup_salon_owner(client, make_salon, make_staff, bearer_headers, "CSV Salon", "csv@test.local")
    client.patch(f"/api/salons/{salon.id}/settings", headers=headers, json={"track_staff_services": True})
    svc_cut = SalonService(salon_id=salon.id, name="=CMD('x')", category="Haircuts & Styling", price_minor=45000, is_active=True)
    db.session.add(svc_cut)
    db.session.commit()
    stf = client.post(f"/api/salons/{salon.id}/service-staff", headers=headers, json={"name": "Priya"}).get_json()
    cust = join_customer(salon.id, name="+Formula Name", email="secret@example.com")
    v1 = _scan(salon, cust)

    save_r = client.put(
        f"/api/salons/{salon.id}/visits/{v1.id}/details",
        headers=headers,
        json={"items": [{"service_id": str(svc_cut.id), "service_staff_id": stf["id"]}]},
    )
    assert save_r.status_code == 200

    res = client.get(f"/api/salons/{salon.id}/tracking/export.csv", headers=headers)
    assert res.status_code == 200
    assert "text/csv" in res.headers["Content-Type"]
    assert "attachment;" in res.headers["Content-Disposition"]
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    body = res.get_data(as_text=True)
    assert "listed_service_value" in body
    assert "payment received" not in body.lower()
    assert "secret@example.com" not in body
    assert "'=CMD('x')" in body
    assert "'+Formula Name" in body
    assert "450.00" in body
    assert AuditLog.query.filter_by(salon_id=salon.id, event_type="visit.logs_exported_csv").count() == 1

    # Voiding excludes it from reports in CSV export too
    void_stamp_atomic(salon=salon, staff=owner, visit_id=v1.id, reason="Mistake")
    res_void = client.get(f"/api/salons/{salon.id}/tracking/export.csv?status=voided", headers=headers)
    assert res_void.status_code == 200
    lines = res_void.get_data(as_text=True).strip().splitlines()
    assert len(lines) == 2
    assert ",voided,saved,yes," in lines[1]
    assert ",no," in lines[1]
