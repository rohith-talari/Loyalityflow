"""Extended Host Admin APIs: cross-salon ops, owner logs CSV (masked), email provider switching, system health."""
from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import date, datetime, time, timedelta, timezone

from flask import Blueprint, Response, current_app, jsonify, request
from sqlalchemy import func, text

from .audit import mask_contact_in_metadata, mask_email, mask_phone
from .email_provider import (
    EmailPayload,
    build_provider_by_name,
    email_sender_address,
    get_quota_snapshot,
    resolve_provider_name,
)
from .extensions import db
from .host_admin import (
    _as_utc,
    _audit,
    _csv_cell,
    _fail_auth,
    _is_pg,
    _require_host_session,
)
from .models import (
    AuditLog,
    Customer,
    CustomerProfile,
    EmailQuotaUsage,
    Message,
    PlatformSettings,
    ReferralAward,
    RefreshToken,
    Reward,
    Salon,
    ServiceStaff,
    SmsQuotaUsage,
    Staff,
    Visit,
    VisitService,
    utcnow,
)
from .sms import get_sms_quota_snapshot

host_ops = Blueprint("host_ops", __name__)


def _parse_uuid(raw: str):
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError):
        return None


def _require_confirm_and_reason(data: dict) -> tuple[str | None, tuple | None]:
    if data.get("confirmed") is not True:
        return None, (jsonify({"error": "Confirmation checkbox is required for this action."}), 400)
    reason = str(data.get("reason") or "").strip()
    if len(reason) < 3:
        return None, (jsonify({"error": "Provide a short reason (at least 3 characters) for the audit log."}), 400)
    return reason[:300], None


def _parse_date_range():
    raw_from = (request.args.get("from") or "").strip()
    raw_to = (request.args.get("to") or "").strip()
    start_utc = None
    end_utc = None
    if raw_from:
        d = date.fromisoformat(raw_from)
        start_utc = datetime.combine(d, time(0, 0), tzinfo=timezone.utc)
    if raw_to:
        d = date.fromisoformat(raw_to)
        end_utc = datetime.combine(d + timedelta(days=1), time(0, 0), tzinfo=timezone.utc)
    return raw_from, raw_to, start_utc, end_utc


# ---------- Salon / Owner / Customer / Service Staff Disable & Re-enable (never delete) ----------

@host_ops.post("/api/host-admin/salons/<salon_id>/status")
def host_set_salon_status(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    data = request.get_json(silent=True) or {}
    reason, err = _require_confirm_and_reason(data)
    if err:
        return err
    if type(data.get("is_active")) is not bool:
        return jsonify({"error": "is_active must be true or false"}), 400
    is_active = data["is_active"]
    now = utcnow()
    if _is_pg():
        ok = bool(
            db.session.execute(
                text("SELECT lf_host_set_salon_active(:sess, :sid, :act, :now)"),
                {"sess": sess["sid"], "sid": sid, "act": is_active, "now": now},
            ).scalar()
        )
    else:
        sal = db.session.get(Salon, sid)
        ok = bool(sal)
        if sal:
            sal.is_active = is_active
    if not ok:
        return jsonify({"error": "Salon not found"}), 404
    _audit("salon.enabled" if is_active else "salon.disabled", target_salon_id=sid, metadata={"reason": reason})
    db.session.commit()
    return jsonify({"ok": True, "is_active": is_active})


@host_ops.get("/api/host-admin/salons/<salon_id>/owners")
def host_list_owners(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_owners(:sess, :sid, :now)"),
            {"sess": sess["sid"], "sid": sid, "now": now},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "email_masked": mask_email(r["email"]),
                "full_name": r["full_name"],
                "role": r["role"],
                "is_active": bool(r["is_active"]),
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    else:
        items = [
            {
                "id": str(s.id),
                "email_masked": mask_email(s.email),
                "full_name": s.full_name,
                "role": s.role,
                "is_active": bool(s.is_active),
                "created_at": _as_utc(s.created_at).isoformat() if s.created_at else None,
            }
            for s in Staff.query.filter_by(salon_id=sid).order_by(Staff.created_at.asc()).all()
        ]
    return jsonify({"items": items})


@host_ops.post("/api/host-admin/salons/<salon_id>/owners/<staff_id>/status")
def host_set_owner_status(salon_id, staff_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    st_id = _parse_uuid(staff_id)
    if not sid or not st_id:
        return jsonify({"error": "Invalid ID"}), 400
    data = request.get_json(silent=True) or {}
    reason, err = _require_confirm_and_reason(data)
    if err:
        return err
    if type(data.get("is_active")) is not bool:
        return jsonify({"error": "is_active must be true or false"}), 400
    is_active = data["is_active"]
    now = utcnow()
    if _is_pg():
        ok = bool(
            db.session.execute(
                text("SELECT lf_host_set_owner_active(:sess, :sid, :stid, :act, :now)"),
                {"sess": sess["sid"], "sid": sid, "stid": st_id, "act": is_active, "now": now},
            ).scalar()
        )
    else:
        st = Staff.query.filter_by(id=st_id, salon_id=sid).first()
        ok = bool(st and st.role != "platform_admin")
        if ok:
            st.is_active = is_active
            if not is_active:
                RefreshToken.query.filter(RefreshToken.staff_id == st.id, RefreshToken.revoked_at.is_(None)).update(
                    {"revoked_at": now}, synchronize_session=False
                )
    if not ok:
        return jsonify({"error": "Account not found"}), 404
    _audit(
        "owner.enabled" if is_active else "owner.disabled",
        target_salon_id=sid,
        metadata={"staff_id": str(st_id), "reason": reason},
    )
    db.session.commit()
    return jsonify({"ok": True, "is_active": is_active})


@host_ops.get("/api/host-admin/salons/<salon_id>/customers")
def host_list_customers(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_customers(:sess, :sid, :lim, :now)"),
            {"sess": sess["sid"], "sid": sid, "lim": 200, "now": now},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "member_code": r["member_code"],
                "display_name": r["display_name"],
                "email_masked": mask_email(r["email"]),
                "phone_masked": mask_phone(r["phone"]),
                "stamps_balance": int(r["stamps_balance"]),
                "lifetime_stamps": int(r["lifetime_stamps"]),
                "loyalty_badge": r["loyalty_badge"],
                "marketing_ok": bool(r["marketing_ok"]),
                "sms_ok": bool(r["sms_ok"]),
                "is_active": bool(r["is_active"]),
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    else:
        rows = (
            db.session.query(Customer, CustomerProfile)
            .outerjoin(CustomerProfile, CustomerProfile.customer_id == Customer.id)
            .filter(Customer.salon_id == sid)
            .order_by(Customer.created_at.desc())
            .limit(200)
            .all()
        )
        items = [
            {
                "id": str(c.id),
                "member_code": c.member_code,
                "display_name": c.display_name,
                "email_masked": mask_email(p.email if p else None),
                "phone_masked": mask_phone(p.phone if p else None),
                "stamps_balance": int(c.stamps_balance),
                "lifetime_stamps": int(c.lifetime_stamps),
                "loyalty_badge": c.loyalty_badge,
                "marketing_ok": bool(p and p.marketing_ok and p.opted_out_at is None),
                "sms_ok": bool(p and p.sms_ok and p.opted_out_at is None),
                "is_active": bool(c.is_active),
                "created_at": _as_utc(c.created_at).isoformat() if c.created_at else None,
            }
            for c, p in rows
        ]
    return jsonify({"items": items})


@host_ops.post("/api/host-admin/salons/<salon_id>/customers/<customer_id>/status")
def host_set_customer_status(salon_id, customer_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    cid = _parse_uuid(customer_id)
    if not sid or not cid:
        return jsonify({"error": "Invalid ID"}), 400
    data = request.get_json(silent=True) or {}
    reason, err = _require_confirm_and_reason(data)
    if err:
        return err
    if type(data.get("is_active")) is not bool:
        return jsonify({"error": "is_active must be true or false"}), 400
    is_active = data["is_active"]
    now = utcnow()
    if _is_pg():
        ok = bool(
            db.session.execute(
                text("SELECT lf_host_set_customer_active(:sess, :sid, :cid, :act, :now)"),
                {"sess": sess["sid"], "sid": sid, "cid": cid, "act": is_active, "now": now},
            ).scalar()
        )
    else:
        c = Customer.query.filter_by(id=cid, salon_id=sid).first()
        ok = bool(c)
        if c:
            c.is_active = is_active
    if not ok:
        return jsonify({"error": "Customer card not found"}), 404
    _audit(
        "customer_card.enabled" if is_active else "customer_card.disabled",
        target_salon_id=sid,
        metadata={"customer_id": str(cid), "reason": reason},
    )
    db.session.commit()
    return jsonify({"ok": True, "is_active": is_active})


@host_ops.get("/api/host-admin/salons/<salon_id>/visits")
def host_list_visits(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_visits(:sess, :sid, :lim, :now)"),
            {"sess": sess["sid"], "sid": sid, "lim": 150, "now": now},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "customer_name": r["customer_name"],
                "member_code": r["member_code"],
                "status": r["status"],
                "details_status": r["details_status"],
                "stamped_at": _as_utc(r["stamped_at"]).isoformat() if r["stamped_at"] else None,
                "void_reason": r["void_reason"],
                "services_summary": r["services_summary"],
                "listed_value_minor": int(r["listed_value_minor"] or 0),
            }
            for r in rows
        ]
    else:
        rows = (
            db.session.query(Visit, Customer)
            .join(Customer, Customer.id == Visit.customer_id)
            .filter(Visit.salon_id == sid)
            .order_by(Visit.stamped_at.desc())
            .limit(150)
            .all()
        )
        items = []
        for v, c in rows:
            vs_rows = VisitService.query.filter_by(visit_id=v.id).order_by(VisitService.sort_order.asc()).all()
            items.append(
                {
                    "id": str(v.id),
                    "customer_name": c.display_name,
                    "member_code": c.member_code,
                    "status": v.status,
                    "details_status": v.details_status,
                    "stamped_at": _as_utc(v.stamped_at).isoformat() if v.stamped_at else None,
                    "void_reason": v.void_reason,
                    "services_summary": ", ".join(f"{x.service_name_snapshot} ({x.staff_name_snapshot})" for x in vs_rows),
                    "listed_value_minor": sum(int(x.price_minor_snapshot or 0) for x in vs_rows),
                }
            )
    return jsonify({"items": items})


@host_ops.get("/api/host-admin/salons/<salon_id>/service-staff")
def host_list_service_staff(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_service_staff(:sess, :sid, :now)"),
            {"sess": sess["sid"], "sid": sid, "now": now},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "phone_masked": mask_phone(r["phone"]),
                "is_active": bool(r["is_active"]),
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    else:
        items = [
            {
                "id": str(s.id),
                "name": s.name,
                "phone_masked": mask_phone(s.phone),
                "is_active": bool(s.is_active),
                "created_at": _as_utc(s.created_at).isoformat() if s.created_at else None,
            }
            for s in ServiceStaff.query.filter_by(salon_id=sid).order_by(ServiceStaff.is_active.desc(), ServiceStaff.name.asc()).all()
        ]
    return jsonify({"items": items})


@host_ops.post("/api/host-admin/salons/<salon_id>/service-staff/<staff_id>/status")
def host_set_service_staff_status(salon_id, staff_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    st_id = _parse_uuid(staff_id)
    if not sid or not st_id:
        return jsonify({"error": "Invalid ID"}), 400
    data = request.get_json(silent=True) or {}
    reason, err = _require_confirm_and_reason(data)
    if err:
        return err
    if type(data.get("is_active")) is not bool:
        return jsonify({"error": "is_active must be true or false"}), 400
    is_active = data["is_active"]
    now = utcnow()
    if _is_pg():
        ok = bool(
            db.session.execute(
                text("SELECT lf_host_set_service_staff_active(:sess, :sid, :stid, :act, :now)"),
                {"sess": sess["sid"], "sid": sid, "stid": st_id, "act": is_active, "now": now},
            ).scalar()
        )
    else:
        s = ServiceStaff.query.filter_by(id=st_id, salon_id=sid).first()
        ok = bool(s)
        if s:
            s.is_active = is_active
    if not ok:
        return jsonify({"error": "Service staff not found"}), 404
    _audit(
        "service_staff.enabled" if is_active else "service_staff.disabled",
        target_salon_id=sid,
        metadata={"service_staff_id": str(st_id), "reason": reason},
    )
    db.session.commit()
    return jsonify({"ok": True, "is_active": is_active})


@host_ops.get("/api/host-admin/salons/<salon_id>/rewards")
def host_list_rewards(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_rewards(:sess, :sid, :lim, :now)"),
            {"sess": sess["sid"], "sid": sid, "lim": 150, "now": now},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "customer_name": r["customer_name"],
                "reward_name": r["reward_name"],
                "redemption_code": r["redemption_code"],
                "status": r["status"],
                "source_type": r["source_type"],
                "expires_at": _as_utc(r["expires_at"]).isoformat() if r["expires_at"] else None,
                "redeemed_at": _as_utc(r["redeemed_at"]).isoformat() if r["redeemed_at"] else None,
            }
            for r in rows
        ]
    else:
        rows = (
            db.session.query(Reward, Customer)
            .join(Customer, Customer.id == Reward.customer_id)
            .filter(Reward.salon_id == sid)
            .order_by(Reward.created_at.desc())
            .limit(150)
            .all()
        )
        items = [
            {
                "id": str(r.id),
                "customer_name": c.display_name,
                "reward_name": r.reward_name,
                "redemption_code": r.redemption_code,
                "status": r.status,
                "source_type": r.source_type,
                "expires_at": _as_utc(r.expires_at).isoformat() if r.expires_at else None,
                "redeemed_at": _as_utc(r.redeemed_at).isoformat() if r.redeemed_at else None,
            }
            for r, c in rows
        ]
    return jsonify({"items": items})


@host_ops.get("/api/host-admin/salons/<salon_id>/referrals")
def host_list_referrals(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_referrals(:sess, :sid, :lim, :now)"),
            {"sess": sess["sid"], "sid": sid, "lim": 150, "now": now},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "referrer_name": r["referrer_name"],
                "referred_name": r["referred_name"],
                "bonus_stamps": int(r["bonus_stamps"]),
                "status": r["status"],
                "awarded_at": _as_utc(r["awarded_at"]).isoformat() if r["awarded_at"] else None,
                "reversed_at": _as_utc(r["reversed_at"]).isoformat() if r["reversed_at"] else None,
                "reversal_reason": r["reversal_reason"],
            }
            for r in rows
        ]
    else:
        rows = ReferralAward.query.filter_by(salon_id=sid).order_by(ReferralAward.awarded_at.desc()).limit(150).all()
        custs = {c.id: c.display_name for c in Customer.query.filter_by(salon_id=sid).all()}
        items = [
            {
                "id": str(r.id),
                "referrer_name": custs.get(r.referrer_customer_id, "—"),
                "referred_name": custs.get(r.referred_customer_id, "—"),
                "bonus_stamps": int(r.bonus_stamps),
                "status": r.status,
                "awarded_at": _as_utc(r.awarded_at).isoformat() if r.awarded_at else None,
                "reversed_at": _as_utc(r.reversed_at).isoformat() if r.reversed_at else None,
                "reversal_reason": r.reversal_reason,
            }
            for r in rows
        ]
    return jsonify({"items": items})


@host_ops.get("/api/host-admin/salons/<salon_id>/email-usage")
def host_email_usage(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_email_usage(:sess, :sid, :now)"),
            {"sess": sess["sid"], "sid": sid, "now": now},
        ).mappings().all()
        counts = [{"channel": r["channel"], "status": r["status"], "count": int(r["count"])} for r in rows]
    else:
        rows = (
            db.session.query(Message.channel, Message.status, func.count(Message.id))
            .filter(Message.salon_id == sid)
            .group_by(Message.channel, Message.status)
            .all()
        )
        counts = [{"channel": ch, "status": st, "count": int(cnt)} for ch, st, cnt in rows]
    return jsonify(
        {
            "counts": counts,
            "global_email": get_quota_snapshot(current_app.config, now_utc=now),
            "global_sms": get_sms_quota_snapshot(current_app.config, now_utc=now),
        }
    )


# ---------- Owner Activity Logs & Masked CSV Download (Audited!) ----------

def _query_salon_logs(session_id, sid: uuid.UUID | None, start_utc, end_utc, event_type: str, limit: int):
    now = utcnow()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_salon_audit_logs(:sess, :sid, :fr, :to, :ev, :lim, :now)"),
            {
                "sess": session_id,
                "sid": sid,
                "fr": start_utc,
                "to": end_utc,
                "ev": event_type,
                "lim": limit,
                "now": now,
            },
        ).mappings().all()
        return [
            {
                "id": str(r["id"]),
                "salon_id": str(r["salon_id"]) if r["salon_id"] else None,
                "actor_staff_id": str(r["actor_staff_id"]) if r["actor_staff_id"] else None,
                "actor_type": r["actor_type"],
                "event_type": r["event_type"],
                "entity_type": r["entity_type"],
                "entity_id": str(r["entity_id"]) if r["entity_id"] else None,
                "metadata": mask_contact_in_metadata(r["metadata_json"] or {}),
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    q = AuditLog.query
    if sid is not None:
        q = q.filter(AuditLog.salon_id == sid)
    if start_utc is not None:
        q = q.filter(AuditLog.created_at >= start_utc)
    if end_utc is not None:
        q = q.filter(AuditLog.created_at < end_utc)
    if event_type:
        q = q.filter(AuditLog.event_type.ilike(f"%{event_type}%"))
    rows = q.order_by(AuditLog.created_at.desc()).limit(limit).all()
    return [
        {
            "id": str(r.id),
            "salon_id": str(r.salon_id) if r.salon_id else None,
            "actor_staff_id": str(r.actor_staff_id) if r.actor_staff_id else None,
            "actor_type": r.actor_type,
            "event_type": r.event_type,
            "entity_type": r.entity_type,
            "entity_id": str(r.entity_id) if r.entity_id else None,
            "metadata": mask_contact_in_metadata(r.metadata_json or {}),
            "created_at": _as_utc(r.created_at).isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@host_ops.get("/api/host-admin/salons/<salon_id>/logs")
def host_salon_logs(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    try:
        raw_from, raw_to, start_utc, end_utc = _parse_date_range()
    except ValueError:
        return jsonify({"error": "Dates must be YYYY-MM-DD"}), 400
    event_type = (request.args.get("event_type") or "").strip()[:64]
    items = _query_salon_logs(sess["sid"], sid, start_utc, end_utc, event_type, 300)
    return jsonify({"items": items, "from": raw_from or None, "to": raw_to or None, "event_type": event_type})


@host_ops.get("/api/host-admin/salons/<salon_id>/logs.csv")
def host_salon_logs_csv(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    sid = _parse_uuid(salon_id)
    if not sid:
        return jsonify({"error": "Invalid salon ID"}), 400
    try:
        raw_from, raw_to, start_utc, end_utc = _parse_date_range()
    except ValueError:
        return jsonify({"error": "Dates must be YYYY-MM-DD"}), 400
    event_type = (request.args.get("event_type") or "").strip()[:64]
    items = _query_salon_logs(sess["sid"], sid, start_utc, end_utc, event_type, 5000)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["created_at", "salon_id", "actor_type", "actor_staff_id", "event_type", "entity_type", "entity_id", "details_masked"])
    for r in items:
        writer.writerow(
            [
                _csv_cell(r["created_at"]),
                _csv_cell(r["salon_id"]),
                _csv_cell(r["actor_type"]),
                _csv_cell(r["actor_staff_id"]),
                _csv_cell(r["event_type"]),
                _csv_cell(r["entity_type"]),
                _csv_cell(r["entity_id"]),
                _csv_cell(json.dumps(r["metadata"], sort_keys=True)),
            ]
        )

    _audit(
        "host.salon_logs_exported_csv",
        target_salon_id=sid,
        metadata={"from": raw_from or None, "to": raw_to or None, "event_type": event_type, "rows": len(items)},
    )
    db.session.commit()
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="salon-{str(sid)[:8]}-logs.csv"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# ---------- Safe Email Provider Switching (Brevo / Amazon SES / SMTP; test required before switch) ----------

def _read_platform_settings(session_id) -> dict:
    now = utcnow()
    if _is_pg():
        row = db.session.execute(
            text("SELECT * FROM lf_host_get_platform_settings(:sess, :now)"),
            {"sess": session_id, "now": now},
        ).mappings().first()
        if row:
            return {
                "email_provider": row["email_provider"] or "",
                "email_from": row["email_from"] or "",
                "email_from_name": row["email_from_name"] or "LoyaltyFlow",
                "ses_region": row["ses_region"] or "ap-south-1",
                "email_test_ok_at": _as_utc(row["email_test_ok_at"]).isoformat() if row["email_test_ok_at"] else None,
                "email_test_provider": row["email_test_provider"] or "",
                "email_test_sender": row["email_test_sender"] or "",
                "email_test_recipient_masked": row["email_test_recipient_masked"] or "",
                "audit_retention_days": int(row["audit_retention_days"] or 365),
                "last_backup_at": _as_utc(row["last_backup_at"]).isoformat() if row["last_backup_at"] else None,
                "last_backup_status": row["last_backup_status"] or "",
            }
    else:
        row = db.session.get(PlatformSettings, "global")
        if row:
            return {
                "email_provider": row.email_provider or "",
                "email_from": row.email_from or "",
                "email_from_name": row.email_from_name or "LoyaltyFlow",
                "ses_region": row.ses_region or "ap-south-1",
                "email_test_ok_at": _as_utc(row.email_test_ok_at).isoformat() if row.email_test_ok_at else None,
                "email_test_provider": row.email_test_provider or "",
                "email_test_sender": row.email_test_sender or "",
                "email_test_recipient_masked": row.email_test_recipient_masked or "",
                "audit_retention_days": int(row.audit_retention_days or 365),
                "last_backup_at": _as_utc(row.last_backup_at).isoformat() if row.last_backup_at else None,
                "last_backup_status": row.last_backup_status or "",
            }
    return {
        "email_provider": "",
        "email_from": "",
        "email_from_name": "LoyaltyFlow",
        "ses_region": current_app.config.get("AWS_SES_REGION", "ap-south-1"),
        "email_test_ok_at": None,
        "email_test_provider": "",
        "email_test_sender": "",
        "email_test_recipient_masked": "",
        "audit_retention_days": int(current_app.config.get("AUDIT_RETENTION_DAYS", 365)),
        "last_backup_at": None,
        "last_backup_status": "",
    }


@host_ops.get("/api/host-admin/email-settings")
def host_get_email_settings():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    cfg = current_app.config
    ps = _read_platform_settings(sess["sid"])
    return jsonify(
        {
            "settings": ps,
            "active_provider": resolve_provider_name(cfg),
            "active_from_email": email_sender_address(cfg),
            "env_keys_present": {
                "brevo_api_key": bool(cfg.get("BREVO_API_KEY")),
                "aws_access_key_id": bool(cfg.get("AWS_ACCESS_KEY_ID")),
                "aws_secret_access_key": bool(cfg.get("AWS_SECRET_ACCESS_KEY")),
                "smtp_host": bool(cfg.get("SMTP_HOST")),
            },
            "global_email_quota": {
                **get_quota_snapshot(cfg),
                "codes_only": True,
            },
            "codes_only_email": True,
            "global_sms_quota": get_sms_quota_snapshot(cfg),
        }
    )


@host_ops.post("/api/host-admin/email-settings/test")
def host_test_email_provider():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    data = request.get_json(silent=True) or {}
    provider_name = str(data.get("provider") or "").strip().lower()
    sender = str(data.get("from_email") or "").strip().lower()
    from_name = str(data.get("from_name") or "LoyaltyFlow").strip()[:120]
    ses_region = str(data.get("ses_region") or current_app.config.get("AWS_SES_REGION") or "ap-south-1").strip()
    recipient = str(data.get("test_to") or "").strip().lower()

    if provider_name not in ("brevo", "ses", "smtp"):
        return jsonify({"error": "Choose brevo, ses, or smtp."}), 400
    if "@" not in sender or sender.endswith(".local"):
        return jsonify({"error": "Enter a verified sender email address."}), 400
    if "@" not in recipient:
        return jsonify({"error": "Enter a valid recipient email address for the test."}), 400

    adapter = build_provider_by_name(provider_name, current_app.config, ses_region=ses_region)
    res = adapter.send(
        EmailPayload(
            to=recipient,
            subject="LoyaltyFlow email provider test",
            text=f"Test email via {provider_name.upper()} from {sender}.",
            from_email=sender,
            from_name=from_name,
        )
    )
    if not res.ok:
        _audit(
            "email_provider.test_failed",
            metadata={"provider": provider_name, "sender": mask_email(sender), "error": (res.error or "")[:180]},
        )
        db.session.commit()
        return jsonify({"ok": False, "error": res.error or "Provider test failed."}), 502

    now = utcnow()
    masked_to = mask_email(recipient)
    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_record_email_test(:sess, :prov, :snd, :to, :now)"),
            {"sess": sess["sid"], "prov": provider_name, "snd": sender, "to": masked_to, "now": now},
        )
    else:
        ps = db.session.get(PlatformSettings, "global")
        if not ps:
            ps = PlatformSettings(id="global")
            db.session.add(ps)
        ps.email_test_ok_at = now
        ps.email_test_provider = provider_name
        ps.email_test_sender = sender
        ps.email_test_recipient_masked = masked_to
    _audit(
        "email_provider.test_passed",
        metadata={"provider": provider_name, "sender": sender, "to": masked_to},
    )
    db.session.commit()
    return jsonify({"ok": True, "provider": provider_name, "sender": sender, "tested_at": now.isoformat()})


@host_ops.post("/api/host-admin/email-settings/switch")
def host_switch_email_provider():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    data = request.get_json(silent=True) or {}
    reason, err = _require_confirm_and_reason(data)
    if err:
        return err
    provider_name = str(data.get("provider") or "").strip().lower()
    sender = str(data.get("from_email") or "").strip().lower()
    from_name = str(data.get("from_name") or "LoyaltyFlow").strip()[:120]
    ses_region = str(data.get("ses_region") or current_app.config.get("AWS_SES_REGION") or "ap-south-1").strip()
    if provider_name not in ("brevo", "ses", "smtp"):
        return jsonify({"error": "Choose brevo, ses, or smtp."}), 400
    if "@" not in sender or sender.endswith(".local"):
        return jsonify({"error": "Enter a verified sender email address."}), 400

    now = utcnow()
    if _is_pg():
        outcome = db.session.execute(
            text("SELECT lf_host_switch_email_provider(:sess, :prov, :snd, :fn, :reg, :now)"),
            {"sess": sess["sid"], "prov": provider_name, "snd": sender, "fn": from_name, "reg": ses_region, "now": now},
        ).scalar()
        if outcome != "ok":
            return jsonify({"error": "Send a successful test email for this exact provider and sender first (within 24 hours)."}), 409
    else:
        ps = db.session.get(PlatformSettings, "global")
        tested_at = _as_utc(ps.email_test_ok_at) if (ps and ps.email_test_ok_at) else None
        if (
            not ps
            or not tested_at
            or tested_at < now - timedelta(hours=24)
            or (ps.email_test_provider or "").lower() != provider_name
            or (ps.email_test_sender or "").lower() != sender
        ):
            return jsonify({"error": "Send a successful test email for this exact provider and sender first (within 24 hours)."}), 409
        ps.email_provider = provider_name
        ps.email_from = sender
        ps.email_from_name = from_name
        ps.ses_region = ses_region
        ps.updated_at = now

    _audit(
        "email_provider.switched",
        metadata={"provider": provider_name, "from_email": sender, "ses_region": ses_region, "reason": reason},
    )
    db.session.commit()
    return jsonify({"ok": True, "provider": provider_name, "from_email": sender, "from_name": from_name})


# ---------- System Health & Retention ----------

@host_ops.get("/api/host-admin/system-health")
def host_system_health():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    now = utcnow()
    db_ok = True
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    redis_ok = True
    try:
        current_app.extensions["redis"].ping()
    except Exception:
        redis_ok = False

    if _is_pg():
        srow = db.session.execute(
            text("SELECT * FROM lf_host_system_stats(:sess, :now)"),
            {"sess": sess["sid"], "now": now},
        ).mappings().first()
        stats = {k: (str(v) if k == "alembic_version" else int(v or 0)) for k, v in dict(srow).items()} if srow else {}
    else:
        eq = db.session.get(EmailQuotaUsage, now.date())
        sq = db.session.get(SmsQuotaUsage, now.date())
        stats = {
            "alembic_version": "sqlite",
            "salons_total": Salon.query.count(),
            "salons_active": Salon.query.filter_by(is_active=True).count(),
            "queued_messages": Message.query.filter_by(status="queued").count(),
            "sending_messages": Message.query.filter_by(status="sending").count(),
            "failed_messages": Message.query.filter_by(status="failed").count(),
            "sent_today_email": (int(eq.transactional_sent) + int(eq.marketing_sent)) if eq else 0,
            "sent_today_sms": (int(sq.transactional_sent) + int(sq.marketing_sent)) if sq else 0,
            "email_daily_cap": int(current_app.config.get("EMAIL_DAILY_GLOBAL_LIMIT", 300)),
            "sms_daily_cap": int(current_app.config.get("SMS_DAILY_GLOBAL_LIMIT", 200)),
        }

    ps = _read_platform_settings(sess["sid"])
    return jsonify(
        {
            "database_ok": db_ok,
            "redis_ok": redis_ok,
            "stats": stats,
            "active_email_provider": resolve_provider_name(current_app.config),
            "active_email_sender": email_sender_address(current_app.config),
            "audit_retention_days": ps["audit_retention_days"],
            "last_backup_at": ps["last_backup_at"],
            "last_backup_status": ps["last_backup_status"],
            "env_keys_present": {
                "brevo_api_key": bool(current_app.config.get("BREVO_API_KEY")),
                "aws_ses_credentials": bool(
                    current_app.config.get("AWS_ACCESS_KEY_ID") and current_app.config.get("AWS_SECRET_ACCESS_KEY")
                ),
                "razorpay_keys": bool(
                    current_app.config.get("RAZORPAY_KEY_ID") and current_app.config.get("RAZORPAY_KEY_SECRET")
                ),
                "vapid_push_keys": bool(
                    current_app.config.get("VAPID_PUBLIC_KEY")
                    and current_app.config.get("VAPID_PRIVATE_KEY")
                    and current_app.config.get("VAPID_SUBJECT")
                ),
            },
            "server_time": now.isoformat(),
        }
    )


@host_ops.patch("/api/host-admin/retention")
def host_update_retention():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    data = request.get_json(silent=True) or {}
    reason, err = _require_confirm_and_reason(data)
    if err:
        return err
    days = data.get("audit_retention_days")
    if type(days) is not int or not 30 <= days <= 3650:
        return jsonify({"error": "audit_retention_days must be an integer between 30 and 3650"}), 400
    now = utcnow()
    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_update_retention(:sess, :days, :now)"),
            {"sess": sess["sid"], "days": days, "now": now},
        )
    else:
        ps = db.session.get(PlatformSettings, "global")
        if not ps:
            ps = PlatformSettings(id="global")
            db.session.add(ps)
        ps.audit_retention_days = days
        ps.updated_at = now
    _audit("audit.retention_updated", metadata={"audit_retention_days": days, "reason": reason})
    db.session.commit()
    return jsonify({"ok": True, "audit_retention_days": days})
