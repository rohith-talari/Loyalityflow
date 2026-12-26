"""Core 60-min rotating QR display, direct geofenced scan-to-stamp, live owner check-in feed, stamp void & audit."""
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlparse
from uuid import UUID
from zoneinfo import ZoneInfo
from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select
from .auth import current_staff, require_staff
from .extensions import db
from .idempotency import InvalidIdempotencyKeyError, read_idempotency_key
from .loyalty_service import LoyaltyError, scan_to_stamp_atomic, void_stamp_atomic
from .models import AuditLog, Customer, LoyaltyProgram, ReferralAward, Reward, Salon, Visit
from .qr_service import (
    ensure_daily_qr,
    qr_png_data_uri,
    qr_rotation_minutes,
    salon_today,
)
from .rate_limit import rate_limit

api = Blueprint("api", __name__, url_prefix="/api")


def error(message: str, status: int = 400, code: str | None = None, extra: dict | None = None):
    payload = {"error": message}
    if code:
        payload["code"] = code
    if extra:
        payload.update(extra)
    return jsonify(payload), status


def auth_guard(salon_id, *roles):
    """Return (staff, None) or (None, (response, status)) with proper 401 vs 403 semantics."""
    actor = current_staff()
    if not actor:
        err_msg = getattr(g, "auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return None, error(err_msg, 403, "csrf_failed")
        return None, error(err_msg or "Authentication required", 401, "unauthorized")
    authorized = require_staff(salon_id, *roles)
    if not authorized:
        return None, error("Forbidden for this salon or role", 403, "forbidden")
    return authorized, None


def get_salon(salon_id) -> Salon | None:
    try:
        salon = db.session.get(Salon, UUID(str(salon_id)))
    except (ValueError, TypeError):
        return None
    return salon if salon and salon.is_active else None


@api.get("/public/default-salon")
def default_salon():
    """Return the active default salon (prefers 'Sharp Studio', else oldest active salon)."""
    salon = (
        Salon.query.filter_by(is_active=True, name="Sharp Studio")
        .order_by(Salon.created_at.asc())
        .first()
    )
    if not salon:
        salon = Salon.query.filter_by(is_active=True).order_by(Salon.created_at.asc()).first()
    if not salon:
        return error("No active salon provisioned", 404)
    return jsonify({"salon_id": str(salon.id), "name": salon.name, "timezone": salon.timezone})


def _customer_base_url() -> str:
    return str(
        current_app.config.get("PUBLIC_CUSTOMER_BASE_URL")
        or current_app.config.get("PUBLIC_FRONTEND_BASE_URL")
        or ""
    ).strip().rstrip("/")


@api.get("/salons/<salon_id>/public")
def salon_public(salon_id):
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id, is_active=True).first()
    ttl_min = qr_rotation_minutes()
    cust_base = _customer_base_url()
    join_url = f"{cust_base}/join?salon={salon.id}" if cust_base else None
    return jsonify(
        {
            "salon_id": str(salon.id),
            "name": salon.name,
            "timezone": salon.timezone,
            "cooldown_hours": salon.cooldown_hours,
            "geofence_radius_meters": salon.geofence_radius_meters,
            "location_configured": salon.latitude is not None and salon.longitude is not None,
            "qr_rotation_minutes": ttl_min,
            "privacy_policy_version": salon.privacy_policy_version,
            "stamps_required": program.stamps_required if program else 8,
            "reward_name": program.reward_name if program else "Free service",
            "reward_validity_days": program.reward_validity_days if program else 30,
            "referral_bonus_stamps": program.referral_bonus_stamps if program else 1,
            "join_url": join_url,
            "join_qr_data_url": qr_png_data_uri(join_url) if join_url else None,
        }
    )


@api.get("/salons/<salon_id>/display-qr")
def display_qr(salon_id):
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    cust_base = _customer_base_url()
    if not cust_base:
        return error(
            "Customer website URL is not configured (set PUBLIC_CUSTOMER_BASE_URL).",
            503,
            "customer_url_not_configured",
        )
    if current_app.config.get("ENV") == "production":
        cust_host = (urlparse(cust_base).hostname or "").lower()
        if not cust_base.startswith("https://") or cust_host in {"localhost", "127.0.0.1", "::1"}:
            return error(
                "PUBLIC_CUSTOMER_BASE_URL must be a public https:// URL in production.",
                503,
                "customer_url_invalid",
            )
    row, raw = ensure_daily_qr(salon)
    if not raw:
        raw = current_app.extensions["redis"].get(f"salon-qr:{salon.id}:{int(row.window_start.timestamp())}")
    if not raw:
        return error("Salon QR token is temporarily unavailable", 503)

    now = datetime.now(timezone.utc)
    ttl_min = qr_rotation_minutes()
    expires_at = row.expires_at or (now + timedelta(minutes=ttl_min))
    window_start = row.window_start or row.created_at
    total_secs = max(60, int((expires_at - window_start).total_seconds()))
    scan_url = f"{cust_base}/scan?salon={salon.id}&token={raw}"
    return jsonify(
        {
            "salon_id": str(salon.id),
            "salon_name": salon.name,
            "local_date": row.local_date.isoformat(),
            "status": row.status,
            "qr_data_url": qr_png_data_uri(scan_url),
            "scan_url": scan_url,
            "timezone": salon.timezone,
            "location_configured": salon.latitude is not None and salon.longitude is not None,
            "geofence_radius_meters": salon.geofence_radius_meters,
            "server_time": now.isoformat(),
            "window_start": window_start.isoformat(),
            "expires_at": expires_at.isoformat(),
            "rotation_minutes": ttl_min,
            "total_rotation_seconds": total_secs,
            "next_rotation_at": expires_at.isoformat(),
            "seconds_until_rotation": max(0, int((expires_at - now).total_seconds())),
        }
    )


@api.post("/customer/scan")
@rate_limit(30, 60, prefix="customer_scan")
def customer_scan():
    """Authenticated customer scans the active 60-min salon QR with browser geolocation to receive a stamp immediately."""
    from .customer_auth import current_customer

    customer = current_customer()
    if not customer:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return error(err_msg, 403, "csrf_failed")
        return error(err_msg or "Please sign in to collect your stamp.", 401, "unauthorized")

    data = request.get_json(silent=True) or {}
    salon = get_salon(data.get("salon_id") or customer.salon_id)
    qr_token = str(data.get("qr_token") or data.get("token") or data.get("daily_token") or "").strip()
    if not salon or not qr_token:
        return error("salon_id and qr_token are required", 400, "missing_qr")
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")

    try:
        body, status = scan_to_stamp_atomic(
            salon=salon,
            customer=customer,
            qr_token=qr_token,
            latitude=data.get("latitude"),
            longitude=data.get("longitude"),
            accuracy_meters=data.get("accuracy_meters"),
            idempotency_key=idem_key,
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code, exc.extra)


@api.get("/salons/<salon_id>/checkins")
def list_checkins(salon_id):
    """Live owner check-in feed of stamped and voided QR scans."""
    _, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)

    status_filter = request.args.get("status", "").strip().lower()
    date_param = request.args.get("date", "").strip()
    q = (
        db.session.execute(
            select(Visit, Customer)
            .join(Customer, Customer.id == Visit.customer_id)
            .where(Visit.salon_id == salon.id)
            .order_by(Visit.stamped_at.desc())
            .limit(100)
        ).all()
    )
    if date_param:
        try:
            target = date.fromisoformat(date_param)
        except ValueError:
            return error("date must be YYYY-MM-DD")
        tz = ZoneInfo(salon.timezone)
        start_utc = datetime.combine(target, time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        end_utc = datetime.combine(target + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        q = [(v, c) for v, c in q if start_utc <= v.stamped_at < end_utc]
    if status_filter in ("stamped", "voided"):
        q = [(v, c) for v, c in q if v.status == status_filter]

    visit_ids = [v.id for v, _ in q]
    rewards_by_visit: dict = {}
    refs_by_visit: set = set()
    if visit_ids:
        for r in Reward.query.filter(Reward.source_visit_id.in_(visit_ids)).all():
            rewards_by_visit.setdefault(r.source_visit_id, []).append(
                {
                    "id": str(r.id),
                    "reward_name": r.reward_name,
                    "redemption_code": r.redemption_code,
                    "status": r.status,
                    "source_type": r.source_type,
                }
            )
        for ra in ReferralAward.query.filter(ReferralAward.source_visit_id.in_(visit_ids)).all():
            refs_by_visit.add(ra.source_visit_id)

    items = []
    for v, c in q:
        items.append(
            {
                "visit_id": str(v.id),
                "customer_id": str(c.id),
                "customer_name": c.display_name,
                "member_code": c.member_code,
                "loyalty_badge": c.loyalty_badge,
                "stamps_balance": c.stamps_balance,
                "lifetime_stamps": c.lifetime_stamps,
                "status": v.status,
                "distance_meters": round(v.distance_meters, 1) if v.distance_meters is not None else None,
                "accuracy_meters": round(v.accuracy_meters, 1) if v.accuracy_meters is not None else None,
                "stamped_at": v.stamped_at.isoformat(),
                "voided_at": v.voided_at.isoformat() if v.voided_at else None,
                "void_reason": v.void_reason,
                "rewards_unlocked": rewards_by_visit.get(v.id, []),
                "triggered_referral": v.id in refs_by_visit,
            }
        )
    return jsonify({"timezone": salon.timezone, "items": items})


@api.post("/salons/<salon_id>/checkins/<visit_id>/void")
def void_checkin(salon_id, visit_id):
    """Owner/platform_admin voids a stamp, reversing dependent rewards, badges, and referral bonus."""
    staff, err = auth_guard(salon_id, "owner")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    try:
        visit_uuid = UUID(str(visit_id))
    except ValueError:
        return error("Invalid check-in ID")
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason", "")).strip()
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = void_stamp_atomic(
            salon=salon,
            staff=staff,
            visit_id=visit_uuid,
            reason=reason,
            idempotency_key=idem_key,
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code, exc.extra)


@api.get("/salons/<salon_id>/qr-status")
def qr_status(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    row, _ = ensure_daily_qr(salon)
    now = datetime.now(timezone.utc)
    ttl_min = qr_rotation_minutes()
    expires_at = row.expires_at or (now + timedelta(minutes=ttl_min))
    window_start = row.window_start or row.created_at
    total_secs = max(60, int((expires_at - window_start).total_seconds()))
    return jsonify(
        {
            "local_date": row.local_date.isoformat(),
            "status": row.status,
            "timezone": salon.timezone,
            "window_start": window_start.isoformat(),
            "expires_at": expires_at.isoformat(),
            "rotation_minutes": ttl_min,
            "total_rotation_seconds": total_secs,
            "next_rotation_at": expires_at.isoformat(),
            "seconds_until_rotation": max(0, int((expires_at - now).total_seconds())),
        }
    )


@api.get("/salons/<salon_id>/audit-logs")
def audit_logs(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)

    date_param = request.args.get("date", "").strip()
    event_filter = request.args.get("event_type", "").strip()
    tz = ZoneInfo(salon.timezone)
    if date_param:
        try:
            target_date = date.fromisoformat(date_param)
        except ValueError:
            return error("date must be YYYY-MM-DD")
    else:
        target_date = salon_today(salon)

    start_utc = datetime.combine(target_date, time(0, 0), tzinfo=tz).astimezone(timezone.utc)
    end_utc = datetime.combine(target_date + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(timezone.utc)

    q = AuditLog.query.filter(
        AuditLog.salon_id == salon.id,
        AuditLog.created_at >= start_utc,
        AuditLog.created_at < end_utc,
    )
    if event_filter:
        q = q.filter(AuditLog.event_type == event_filter)
    rows = q.order_by(AuditLog.created_at.desc()).limit(200).all()
    return jsonify(
        {
            "date": target_date.isoformat(),
            "timezone": salon.timezone,
            "items": [
                {
                    "id": str(r.id),
                    "event_type": r.event_type,
                    "actor_type": r.actor_type,
                    "actor_staff_id": str(r.actor_staff_id) if r.actor_staff_id else None,
                    "entity_type": r.entity_type,
                    "entity_id": str(r.entity_id) if r.entity_id else None,
                    "metadata": r.metadata_json,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ],
        }
    )
