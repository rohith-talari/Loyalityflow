from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import patch
from PIL import Image
from app.extensions import db
from app.models import CustomerProfile, DailyQr, Visit
from app.security import token_hash
from app.tasks import send_campaigns


def _make_png_bytes() -> bytes:
    img = Image.new("RGB", (320, 200), color=(255, 255, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_menu_preset_edit_and_permissions(client, make_salon, make_staff, bearer_headers):
    salon, *_ = make_salon()
    other_salon, *_ = make_salon(name="Other Salon")
    make_staff("owner@x.com", salon=salon)
    make_staff("other@x.com", salon=other_salon)
    make_staff("desk@x.com", role="staff", salon=salon)
    base = f"/api/salons/{salon.id}/services"

    assert client.get(base).status_code == 401

    owner = bearer_headers("owner@x.com")
    assert client.post(f"{base}/preset", headers=owner).get_json()["added"] == 12
    assert client.post(f"{base}/preset", headers=owner).get_json()["added"] == 0

    service = client.get(base, headers=owner).get_json()["services"][0]
    assert client.patch(f"{base}/{service['id']}", headers=owner, json={"price_minor": -1}).status_code == 400
    assert client.patch(f"{base}/{service['id']}", headers=owner, json={"is_active": False}).status_code == 200

    public = client.get(f"/api/public/salons/{salon.id}/menu").get_json()
    assert len(public["services"]) == 11
    assert public["reward_name"] == "Free service"
    assert public["stamps_required"] == 8

    other = bearer_headers("other@x.com")
    assert client.get(base, headers=other).status_code == 403

    client.delete_cookie("lf_access")
    desk = bearer_headers("desk@x.com")
    assert client.post(f"{base}/preset", headers=desk).status_code == 403


def test_menu_photo_upload_parse_text_and_bulk_publish(client, make_salon, make_staff, bearer_headers):
    salon, *_ = make_salon()
    make_staff("owner@menu.test", salon=salon)
    make_staff("staff@menu.test", role="staff", salon=salon)
    owner = bearer_headers("owner@menu.test")
    base = f"/api/salons/{salon.id}/services"

    # Reject disguised non-image (SVG/HTML)
    bad = client.post(
        f"{base}/import-photo",
        headers=owner,
        data={"file": (BytesIO(b"<svg onload=alert(1)></svg>"), "menu.jpg")},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 400

    # Staff cannot upload
    client.delete_cookie("lf_access")
    staff = bearer_headers("staff@menu.test")
    denied = client.post(
        f"{base}/import-photo",
        headers=staff,
        data={"file": (BytesIO(_make_png_bytes()), "menu.png")},
        content_type="multipart/form-data",
    )
    assert denied.status_code == 403

    # Owner uploads valid PNG -> sanitized JPEG saved, hidden from public until enabled
    with patch("app.menu_parser.extract_text_with_tesseract", return_value="Haircuts\nHaircut & Styling 45 min - ₹350\nBeard Trim - 150\nFacials\nClassic Facial 60 min ₹1200"):
        res = client.post(
            f"{base}/import-photo",
            headers=owner,
            data={"file": (BytesIO(_make_png_bytes()), "menu.png"), "show_on_menu": "false"},
            content_type="multipart/form-data",
        )
    assert res.status_code == 201, res.get_json()
    body = res.get_json()
    assert body["extractor"] == "tesseract"
    assert len(body["services"]) == 3
    photo_id = body["photo"]["id"]

    # Hidden photo returns 404 publicly
    assert client.get(f"/api/public/salons/{salon.id}/menu-photos/{photo_id}").status_code == 404
    # Toggle public visibility -> served as image/jpeg
    assert client.patch(
        f"/api/salons/{salon.id}/menu-photos/{photo_id}",
        headers=owner,
        json={"show_on_menu": True},
    ).status_code == 200
    pub_img = client.get(f"/api/public/salons/{salon.id}/menu-photos/{photo_id}")
    assert pub_img.status_code == 200 and pub_img.mimetype == "image/jpeg"

    # Bulk publish parsed services -> visible in customer menu (upsert idempotent)
    pub = client.post(f"{base}/bulk", headers=owner, json={"services": body["services"]})
    assert pub.status_code == 200 and pub.get_json() == {"added": 3, "updated": 0}
    pub2 = client.post(f"{base}/bulk", headers=owner, json={"services": body["services"]})
    assert pub2.status_code == 200 and pub2.get_json() == {"added": 0, "updated": 3}

    menu_json = client.get(f"/api/public/salons/{salon.id}/menu").get_json()
    names = {s["name"] for s in menu_json["services"]}
    assert {"Haircut & Styling", "Beard Trim", "Classic Facial"} == names
    assert len(menu_json["photos"]) == 1

    # Paste text endpoint works cleanly too
    parsed = client.post(
        f"{base}/parse-text",
        headers=owner,
        json={"text": "Color\nGlobal Hair Colour 120 min Rs. 1,800"},
    )
    assert parsed.status_code == 200
    item = parsed.get_json()["services"][0]
    assert item["category"] == "Color & Texture"
    assert item["price_minor"] == 180000
    assert item["duration_minutes"] == 120


def test_service_reminders_and_salon_updates_email_and_sms_with_opt_out(
    app, client, make_salon, make_staff, bearer_headers, customer_headers
):
    salon, *_ = make_salon(name="Velvet Cuts")
    salon.sms_reminders_enabled = True
    salon.service_reminders_enabled = True
    db.session.commit()

    make_staff("owner@velvet.test", salon=salon)
    owner = bearer_headers("owner@velvet.test")
    client.post(f"/api/salons/{salon.id}/services/preset", headers=owner)
    svcs = client.get(f"/api/salons/{salon.id}/services", headers=owner).get_json()["services"]
    haircut = next(s for s in svcs if s["name"] == "Haircut & Styling")
    keratin = next(s for s in svcs if s["name"] == "Keratin Smoothing")

    # Alice opts into BOTH email & SMS; Bob opts out of both; Carol has email only
    alice_h, alice = customer_headers(salon.id, name="Alice", email="alice@v.test", phone="+919876543210", marketing_ok=True, sms_ok=True)
    _, bob = customer_headers(salon.id, name="Bob", email="bob@v.test", phone="+919876543211", marketing_ok=False, sms_ok=False)
    _, carol = customer_headers(salon.id, name="Carol", email="carol@v.test", marketing_ok=True, sms_ok=False)

    # Create visits 40 days ago (haircut 28d reminder due; keratin 120d NOT due yet)
    old_qr = DailyQr(
        salon_id=salon.id,
        local_date=(datetime.now(timezone.utc) - timedelta(days=40)).date(),
        window_start=datetime.now(timezone.utc) - timedelta(days=40, hours=1),
        expires_at=datetime.now(timezone.utc) - timedelta(days=40),
        token_hash=token_hash("old-rem-qr"),
        status="expired",
        created_at=datetime.now(timezone.utc) - timedelta(days=40, hours=1),
    )
    db.session.add(old_qr)
    db.session.flush()
    t_old = datetime.now(timezone.utc) - timedelta(days=40)
    v_alice = Visit(
        salon_id=salon.id,
        customer_id=__import__("uuid").UUID(alice["id"]),
        daily_qr_id=old_qr.id,
        status="stamped",
        service_id=__import__("uuid").UUID(haircut["id"]),
        stamped_at=t_old,
        created_at=t_old,
    )
    v_carol = Visit(
        salon_id=salon.id,
        customer_id=__import__("uuid").UUID(carol["id"]),
        daily_qr_id=old_qr.id,
        status="stamped",
        service_id=__import__("uuid").UUID(keratin["id"]),
        stamped_at=t_old,
        created_at=t_old,
    )
    db.session.add_all([v_alice, v_carol])
    db.session.commit()

    # Check-in feed tagging works
    tag = client.patch(
        f"/api/salons/{salon.id}/checkins/{v_alice.id}/service",
        headers=owner,
        json={"service_id": haircut["id"]},
    )
    assert tag.status_code == 200 and tag.get_json()["service_id"] == haircut["id"]

    sent_emails, sent_sms = [], []
    res = send_campaigns(
        only_salon_id=salon.id,
        sender=lambda **kw: (sent_emails.append(kw), True)[1],
        sms_sender=lambda **kw: (sent_sms.append(kw), True)[1],
    )
    from app.models import CustomerInboxItem

    # Alice gets 1 haircut reminder in Updates Inbox + 1 SMS; ZERO emails; Carol's keratin 120d not due yet (0)
    assert sent_emails == []
    alice_inbox = CustomerInboxItem.query.filter_by(salon_id=salon.id, customer_id=__import__("uuid").UUID(alice["id"])).all()
    carol_inbox = CustomerInboxItem.query.filter_by(salon_id=salon.id, customer_id=__import__("uuid").UUID(carol["id"])).all()
    assert any("Haircut & Styling" in it.title for it in alice_inbox)
    assert not any("Keratin" in it.title for it in carol_inbox)
    assert any(s["to"] == "+919876543210" and "Haircut & Styling" in s["text"] for s in sent_sms)
    assert not any(s["to"] == "+919876543211" for s in sent_sms)
    assert res["sms_sent"] == 1

    # Salon update posts publicly & sends SMS only to opted-in clients (NEVER promotional emails)
    sent_emails.clear()
    sent_sms.clear()
    with patch("app.tasks.deliver_email", side_effect=lambda **kw: (sent_emails.append(kw), True)[1]), patch(
        "app.tasks.deliver_sms", side_effect=lambda **kw: (sent_sms.append(kw), True)[1]
    ):
        upd = client.post(
            f"/api/salons/{salon.id}/updates",
            headers=owner,
            json={"title": "Festive Offer", "body": "20% off all facials this week!", "send_email": True, "send_sms": True, "is_public": True},
        )
    assert upd.status_code == 201, upd.get_json()
    assert sent_emails == []
    assert [s["to"] for s in sent_sms] == ["+919876543210"]

    # Update appears on public customer menu AND customer card!
    menu_updates = client.get(f"/api/public/salons/{salon.id}/menu").get_json()["updates"]
    assert any(u["title"] == "Festive Offer" for u in menu_updates)
    card_updates = client.get("/api/customer/card", headers=alice_h).get_json()["public_updates"]
    assert any(u["title"] == "Festive Offer" for u in card_updates)

    # Customer can toggle email & SMS preferences independently
    pref_res = client.post(
        "/api/customer/preferences",
        headers=alice_h,
        json={"marketing_ok": False, "sms_ok": True},
    )
    assert pref_res.status_code == 200
    assert pref_res.get_json()["marketing_ok"] is False
    assert pref_res.get_json()["sms_ok"] is True
    alice_prof = CustomerProfile.query.filter_by(customer_id=__import__("uuid").UUID(alice["id"])).one()
    assert alice_prof.marketing_ok is False and alice_prof.sms_ok is True
