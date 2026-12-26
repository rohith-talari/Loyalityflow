"""JWT access + refresh authentication (HttpOnly cookies + Bearer header), RBAC, admin provisioning & settings."""
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import jwt
from flask import Blueprint, current_app, g, jsonify, make_response, request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .extensions import db
from .geo import parse_coordinates
from .models import (
    Customer,
    CustomerProfile,
    LoyaltyProgram,
    RefreshToken,
    Reward,
    Salon,
    Staff,
    StaffCredential,
    Visit,
    utcnow,
)
from .qr_service import ensure_daily_qr
from .rate_limit import client_ip, rate_limit
from .security import constant_time_equal, hash_ip, hash_password, new_token, token_hash, verify_password

auth = Blueprint("auth", __name__, cli_group=None)

TENANT_ROLES = ("owner", "manager", "receptionist", "staff")
ALL_ROLES = ("platform_admin",) + TENANT_ROLES
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def fail(message: str, status: int = 400):
    return jsonify({"error": message}), status


def validate_timezone(tz_name: str) -> bool:
    try:
        ZoneInfo(tz_name)
        return True
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return False


def _issue_access_jwt(staff: Staff) -> str:
    now = datetime.now(timezone.utc)
    ttl = current_app.config["JWT_ACCESS_TTL_SECONDS"]
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["JWT_AUDIENCE"],
        "sub": str(staff.id),
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "role": staff.role,
        "typ": "access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")


def _issue_refresh_jwt(staff: Staff, family_id: uuid.UUID | None = None) -> tuple[str, RefreshToken]:
    now = utcnow()
    ttl = current_app.config["JWT_REFRESH_TTL_SECONDS"]
    jti = uuid.uuid4().hex
    fam = family_id or uuid.uuid4()
    exp = now + timedelta(seconds=ttl)
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["JWT_AUDIENCE"],
        "sub": str(staff.id),
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "role": staff.role,
        "typ": "refresh",
        "jti": jti,
        "fam": str(fam),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    raw = jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")
    row = RefreshToken(
        staff_id=staff.id,
        jti=jti,
        family_id=fam,
        token_hash=token_hash(raw),
        expires_at=exp,
        user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
        ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
        created_at=now,
    )
    db.session.add(row)
    return raw, row


def _decode_jwt(raw: str, expected_type: str) -> dict | None:
    try:
        payload = jwt.decode(
            raw,
            current_app.config["JWT_SECRET_KEY"],
            algorithms=["HS256"],
            audience=current_app.config["JWT_AUDIENCE"],
            issuer=current_app.config["JWT_ISSUER"],
        )
        if payload.get("typ") != expected_type:
            return None
        return payload
    except jwt.PyJWTError:
        return None


def _set_auth_cookies(response, access_jwt: str, refresh_jwt: str, csrf_token: str) -> None:
    cfg = current_app.config
    common = {
        "secure": cfg["COOKIE_SECURE"],
        "samesite": cfg["COOKIE_SAMESITE"],
        "domain": cfg["COOKIE_DOMAIN"],
    }
    response.set_cookie(
        cfg["JWT_ACCESS_COOKIE_NAME"],
        access_jwt,
        max_age=cfg["JWT_ACCESS_TTL_SECONDS"],
        httponly=True,
        path="/",
        **common,
    )
    response.set_cookie(
        cfg["JWT_REFRESH_COOKIE_NAME"],
        refresh_jwt,
        max_age=cfg["JWT_REFRESH_TTL_SECONDS"],
        httponly=True,
        path="/api/auth",
        **common,
    )
    response.set_cookie(
        cfg["CSRF_COOKIE_NAME"],
        csrf_token,
        max_age=cfg["JWT_REFRESH_TTL_SECONDS"],
        httponly=False,
        path="/",
        **common,
    )


def _clear_auth_cookies(response) -> None:
    cfg = current_app.config
    response.delete_cookie(cfg["JWT_ACCESS_COOKIE_NAME"], path="/", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(cfg["JWT_REFRESH_COOKIE_NAME"], path="/api/auth", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(cfg["CSRF_COOKIE_NAME"], path="/", domain=cfg["COOKIE_DOMAIN"])


def _user_summary(staff: Staff) -> dict:
    salon = db.session.get(Salon, staff.salon_id) if staff.salon_id else None
    return {
        "id": str(staff.id),
        "email": staff.email,
        "full_name": staff.full_name,
        "role": staff.role,
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "salon_name": salon.name if salon else None,
        "salon_timezone": salon.timezone if salon else None,
    }


def _session_response(staff: Staff, *, family_id: uuid.UUID | None = None, status: int = 200):
    access_jwt = _issue_access_jwt(staff)
    refresh_jwt, _ = _issue_refresh_jwt(staff, family_id=family_id)
    csrf_token = new_token(18)
    db.session.commit()
    body = {
        "access_token": access_jwt,
        "refresh_token": refresh_jwt,
        "csrf_token": csrf_token,
        "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "role": staff.role,
        "user": _user_summary(staff),
    }
    resp = make_response(jsonify(body), status)
    _set_auth_cookies(resp, access_jwt, refresh_jwt, csrf_token)
    return resp


def _verify_csrf_if_cookie_auth() -> bool:
    if request.method in SAFE_METHODS:
        return True
    csrf_cookie = request.cookies.get(current_app.config["CSRF_COOKIE_NAME"], "")
    csrf_header = request.headers.get("X-CSRF-Token", "")
    if not csrf_cookie or not csrf_header:
        return False
    return constant_time_equal(csrf_cookie, csrf_header)


def current_staff(*, enforce_csrf: bool = True) -> Staff | None:
    """Resolve authenticated staff from Bearer header (preferred) or HttpOnly access cookie."""
    header = request.headers.get("Authorization", "")
    used_cookie = False
    raw = ""
    if header.startswith("Bearer "):
        raw = header[7:].strip()
    else:
        raw = request.cookies.get(current_app.config["JWT_ACCESS_COOKIE_NAME"], "")
        used_cookie = bool(raw)

    if not raw:
        return None
    if used_cookie and enforce_csrf and not _verify_csrf_if_cookie_auth():
        g.auth_error = "Invalid or missing CSRF token"
        return None

    payload = _decode_jwt(raw, "access")
    if not payload or payload.get("role") == "customer":
        return None
    try:
        staff_uuid = uuid.UUID(payload["sub"])
    except (KeyError, ValueError, TypeError):
        return None

    staff = db.session.get(Staff, staff_uuid)
    if not staff or not staff.is_active:
        return None
    if staff.salon_id is not None:
        salon = db.session.get(Salon, staff.salon_id)
        if not salon or not salon.is_active:
            return None
    g.current_staff = staff
    return staff


def require_staff(salon_id, *roles) -> Staff | None:
    """Enforce authentication, salon-scoped multi-tenancy, and RBAC roles."""
    staff = current_staff()
    if not staff:
        return None
    try:
        target_salon = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return None

    if staff.role == "platform_admin":
        salon = db.session.get(Salon, target_salon)
        return staff if salon and salon.is_active else None

    if staff.salon_id != target_salon:
        return None
    if roles and staff.role not in roles:
        return None
    return staff


def require_platform_admin() -> Staff | None:
    staff = current_staff()
    if not staff or staff.role != "platform_admin":
        return None
    return staff


def _validate_credentials(data: dict) -> tuple[str, str] | None:
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255 or not 10 <= len(password) <= 128:
        return None
    return email, password


@auth.get("/api/auth/config")
def auth_config():
    cfg = current_app.config
    return jsonify(
        {
            "public_signup_enabled": bool(cfg["ALLOW_PUBLIC_SALON_SIGNUP"]),
            "oidc_enabled": bool(cfg["OIDC_ENABLED"]),
            "oidc_issuer": cfg["OIDC_ISSUER"] if cfg["OIDC_ENABLED"] else None,
            "oidc_client_id": cfg["OIDC_CLIENT_ID"] if cfg["OIDC_ENABLED"] else None,
        }
    )


@auth.get("/api/auth/oidc/config")
def oidc_config():
    cfg = current_app.config
    return jsonify(
        {
            "enabled": bool(cfg["OIDC_ENABLED"]),
            "issuer": cfg["OIDC_ISSUER"] if cfg["OIDC_ENABLED"] else None,
            "client_id": cfg["OIDC_CLIENT_ID"] if cfg["OIDC_ENABLED"] else None,
            "redirect_uri": cfg["OIDC_REDIRECT_URI"] if cfg["OIDC_ENABLED"] else None,
        }
    )


@auth.post("/api/auth/oidc/exchange")
def oidc_exchange():
    if not current_app.config.get("OIDC_ENABLED"):
        return fail("OIDC SSO is not enabled on this server. Use email/password login.", 501)
    return fail("OIDC authorization-code exchange adapter is a configuration stub; wire JWKS verification before enabling.", 501)


@auth.post("/api/auth/register")
@rate_limit(10, 3600, prefix="auth_register")
def register():
    if not current_app.config.get("ALLOW_PUBLIC_SALON_SIGNUP", False):
        return fail("Public salon registration is disabled. Contact a platform administrator.", 403)
    data = request.get_json(silent=True) or {}
    login_data = _validate_credentials(data)
    salon_name = str(data.get("salon_name", "")).strip()
    tz_name = str(data.get("timezone", "Asia/Kolkata")).strip() or "Asia/Kolkata"
    if not login_data or not 0 < len(salon_name) <= 160:
        return fail("Enter a salon name, valid email, and password of 10 or more characters")
    if not validate_timezone(tz_name):
        return fail("Invalid IANA timezone")

    salon = Salon(name=salon_name, timezone=tz_name)
    db.session.add(salon)
    db.session.flush()
    staff = Staff(
        salon_id=salon.id,
        email=login_data[0],
        full_name=str(data.get("full_name", "Owner")).strip()[:160],
        role="owner",
    )
    db.session.add_all(
        [
            staff,
            LoyaltyProgram(
                salon_id=salon.id,
                stamps_required=current_app.config["DEFAULT_STAMPS_REQUIRED"],
                reward_validity_days=current_app.config["DEFAULT_REWARD_VALIDITY_DAYS"],
                referral_bonus_stamps=current_app.config["DEFAULT_REFERRAL_BONUS_STAMPS"],
            ),
        ]
    )
    db.session.flush()
    db.session.add(StaffCredential(staff_id=staff.id, email=staff.email, password_hash=hash_password(login_data[1])))
    record_audit(
        "admin.salon.created",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={"name": salon.name, "timezone": salon.timezone, "source": "self_signup"},
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return fail("That email already has an account", 409)
    try:
        ensure_daily_qr(salon)
    except Exception:
        current_app.logger.warning("daily_qr_warmup_failed", extra={"fields": {"salon_id": str(salon.id)}})
    return _session_response(staff, status=201)


@auth.post("/api/auth/login")
@rate_limit(20, 900, prefix="auth_login_ip")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    redis_client = current_app.extensions["redis"]
    lock_key = f"login_fail:{email}"
    if email:
        attempts = int(redis_client.get(lock_key) or 0)
        if attempts >= 5:
            record_audit(
                "auth.login.failed",
                actor_type="staff",
                metadata={"email": email, "reason": "rate_limited"},
            )
            db.session.commit()
            return fail("Too many failed attempts. Try again in 15 minutes.", 429)

    cred = StaffCredential.query.filter_by(email=email).first() if email else None
    staff = db.session.get(Staff, cred.staff_id) if cred else None
    valid, needs_rehash = verify_password(cred.password_hash, password) if (cred and staff and staff.is_active) else (False, False)

    if not valid or not staff:
        if email:
            pipe = redis_client.pipeline()
            pipe.incr(lock_key)
            pipe.expire(lock_key, 900)
            pipe.execute()
        record_audit(
            "auth.login.failed",
            salon_id=staff.salon_id if staff else None,
            actor_staff_id=staff.id if staff else None,
            actor_type="staff",
            metadata={"email": email, "reason": "invalid_credentials"},
        )
        db.session.commit()
        return fail("Email or password is incorrect", 401)

    if needs_rehash:
        cred.password_hash = hash_password(password)
    redis_client.delete(lock_key)
    record_audit(
        "auth.login.succeeded",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff.id,
        metadata={"role": staff.role},
    )
    return _session_response(staff)


@auth.post("/api/auth/refresh")
def refresh():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip()
    if not raw:
        raw = request.cookies.get(current_app.config["JWT_REFRESH_COOKIE_NAME"], "")
    if not raw:
        return fail("Refresh token required", 401)

    payload = _decode_jwt(raw, "refresh")
    if not payload or "jti" not in payload:
        resp = make_response(fail("Invalid or expired refresh token", 401))
        _clear_auth_cookies(resp)
        return resp

    now = utcnow()
    row = db.session.execute(
        select(RefreshToken).where(RefreshToken.jti == payload["jti"]).with_for_update()
    ).scalar_one_or_none()
    if not row or not constant_time_equal(row.token_hash, token_hash(raw)):
        resp = make_response(fail("Refresh token not recognized", 401))
        _clear_auth_cookies(resp)
        return resp

    staff = db.session.get(Staff, row.staff_id)
    if row.revoked_at is not None or row.expires_at <= now or not staff or not staff.is_active:
        # Token family reuse detection: revoke every token in this login family immediately.
        if row.replaced_by_jti is not None:
            RefreshToken.query.filter(
                RefreshToken.family_id == row.family_id, RefreshToken.revoked_at.is_(None)
            ).update({"revoked_at": now}, synchronize_session=False)
            record_audit(
                "auth.refresh.reused",
                salon_id=staff.salon_id if staff else None,
                actor_staff_id=staff.id if staff else None,
                actor_type="staff",
                entity_type="refresh_token",
                entity_id=row.id,
                metadata={"family_id": str(row.family_id)},
            )
            db.session.commit()
        resp = make_response(fail("Session expired. Please sign in again.", 401))
        _clear_auth_cookies(resp)
        return resp

    new_access = _issue_access_jwt(staff)
    new_refresh, new_row = _issue_refresh_jwt(staff, family_id=row.family_id)
    csrf_token = new_token(18)
    row.revoked_at = now
    row.replaced_by_jti = new_row.jti
    record_audit(
        "auth.token.refreshed",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff.id,
    )
    db.session.commit()
    resp = make_response(
        jsonify(
            {
                "access_token": new_access,
                "refresh_token": new_refresh,
                "csrf_token": csrf_token,
                "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
                "salon_id": str(staff.salon_id) if staff.salon_id else None,
                "role": staff.role,
                "user": _user_summary(staff),
            }
        )
    )
    _set_auth_cookies(resp, new_access, new_refresh, csrf_token)
    return resp


@auth.post("/api/auth/logout")
def logout():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip() or request.cookies.get(
        current_app.config["JWT_REFRESH_COOKIE_NAME"], ""
    )
    staff = current_staff(enforce_csrf=False)
    now = utcnow()
    if raw:
        payload = _decode_jwt(raw, "refresh")
        if payload and "jti" in payload:
            row = RefreshToken.query.filter_by(jti=payload["jti"]).first()
            if row:
                RefreshToken.query.filter(
                    RefreshToken.family_id == row.family_id, RefreshToken.revoked_at.is_(None)
                ).update({"revoked_at": now}, synchronize_session=False)
                if not staff:
                    staff = db.session.get(Staff, row.staff_id)
    record_audit(
        "auth.logout",
        salon_id=staff.salon_id if staff else None,
        actor_staff_id=staff.id if staff else None,
        actor_type="staff",
    )
    db.session.commit()
    resp = make_response(jsonify({"status": "logged_out"}))
    _clear_auth_cookies(resp)
    return resp


@auth.get("/api/auth/me")
def me():
    staff = current_staff(enforce_csrf=False)
    if not staff:
        return fail("Authentication required", 401)
    csrf_token = request.cookies.get(current_app.config["CSRF_COOKIE_NAME"]) or new_token(18)
    salons = []
    if staff.role == "platform_admin":
        salons = [
            {"id": str(s.id), "name": s.name, "timezone": s.timezone}
            for s in Salon.query.filter_by(is_active=True).order_by(Salon.name.asc()).all()
        ]
    elif staff.salon_id:
        salon = db.session.get(Salon, staff.salon_id)
        if salon:
            salons = [{"id": str(salon.id), "name": salon.name, "timezone": salon.timezone}]
    resp = make_response(jsonify({"user": _user_summary(staff), "salons": salons, "csrf_token": csrf_token}))
    if not request.cookies.get(current_app.config["CSRF_COOKIE_NAME"]):
        resp.set_cookie(
            current_app.config["CSRF_COOKIE_NAME"],
            csrf_token,
            max_age=current_app.config["JWT_REFRESH_TTL_SECONDS"],
            httponly=False,
            secure=current_app.config["COOKIE_SECURE"],
            samesite=current_app.config["COOKIE_SAMESITE"],
            domain=current_app.config["COOKIE_DOMAIN"],
            path="/",
        )
    return resp


@auth.post("/api/auth/change-password")
def change_password():
    staff = current_staff()
    if not staff:
        return fail(getattr(g, "auth_error", "Authentication required"), 401)
    data = request.get_json(silent=True) or {}
    current_pw = str(data.get("current_password", ""))
    new_pw = str(data.get("new_password", ""))
    if not 10 <= len(new_pw) <= 128:
        return fail("New password must be 10-128 characters")
    cred = db.session.get(StaffCredential, staff.id)
    ok, _ = verify_password(cred.password_hash, current_pw) if cred else (False, False)
    if not ok:
        return fail("Current password is incorrect", 403)
    now = utcnow()
    cred.password_hash = hash_password(new_pw)
    cred.password_changed_at = now
    RefreshToken.query.filter(RefreshToken.staff_id == staff.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": now}, synchronize_session=False
    )
    record_audit(
        "auth.password.changed",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff.id,
    )
    return _session_response(staff)


# ---------- Platform Admin Provisioning ----------

@auth.get("/api/admin/salons")
def admin_list_salons():
    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    salons = Salon.query.order_by(Salon.created_at.desc()).all()
    items = []
    for s in salons:
        items.append(
            {
                "id": str(s.id),
                "name": s.name,
                "timezone": s.timezone,
                "is_active": s.is_active,
                "cooldown_hours": s.cooldown_hours,
                "members": Customer.query.filter_by(salon_id=s.id).count(),
                "staff_count": Staff.query.filter_by(salon_id=s.id, is_active=True).count(),
                "created_at": s.created_at.isoformat(),
            }
        )
    return jsonify({"items": items})


@auth.post("/api/admin/salons")
def admin_create_salon():
    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    tz_name = str(data.get("timezone", "Asia/Kolkata")).strip() or "Asia/Kolkata"
    if not 0 < len(name) <= 160:
        return fail("Salon name is required (1-160 characters)")
    if not validate_timezone(tz_name):
        return fail("Invalid IANA timezone")

    cooldown = data.get("cooldown_hours", current_app.config["VISIT_COOLDOWN_HOURS"])
    if type(cooldown) is not int or not 0 <= cooldown <= 168:
        return fail("cooldown_hours must be an integer between 0 and 168")

    salon = Salon(name=name, timezone=tz_name, cooldown_hours=cooldown)
    db.session.add(salon)
    db.session.flush()
    program = LoyaltyProgram(
        salon_id=salon.id,
        stamps_required=int(data.get("stamps_required", current_app.config["DEFAULT_STAMPS_REQUIRED"])),
        reward_name=str(data.get("reward_name", "Free service")).strip()[:160] or "Free service",
        reward_validity_days=int(data.get("reward_validity_days", current_app.config["DEFAULT_REWARD_VALIDITY_DAYS"])),
        referral_bonus_stamps=int(data.get("referral_bonus_stamps", current_app.config["DEFAULT_REFERRAL_BONUS_STAMPS"])),
    )
    db.session.add(program)

    owner_email = str(data.get("owner_email", "")).strip().lower()
    owner_password = str(data.get("owner_password", ""))
    owner = None
    if owner_email or owner_password:
        creds = _validate_credentials({"email": owner_email, "password": owner_password})
        if not creds:
            db.session.rollback()
            return fail("Provide a valid owner_email and owner_password (10+ characters)")
        owner = Staff(salon_id=salon.id, email=creds[0], full_name="Owner", role="owner")
        db.session.add(owner)
        db.session.flush()
        db.session.add(StaffCredential(staff_id=owner.id, email=owner.email, password_hash=hash_password(creds[1])))

    record_audit(
        "admin.salon.created",
        salon_id=salon.id,
        actor_staff_id=admin.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={"name": salon.name, "timezone": salon.timezone, "owner_email": owner_email or None},
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return fail("Owner email already exists", 409)
    try:
        ensure_daily_qr(salon)
    except Exception:
        current_app.logger.warning("daily_qr_warmup_failed", extra={"fields": {"salon_id": str(salon.id)}})
    return (
        jsonify(
            {
                "id": str(salon.id),
                "name": salon.name,
                "timezone": salon.timezone,
                "owner_id": str(owner.id) if owner else None,
            }
        ),
        201,
    )


@auth.post("/api/admin/salons/<salon_id>/staff")
def admin_create_staff(salon_id):
    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    return _create_staff_member(salon_id, actor=admin, allow_owner=True)


# ---------- Salon Settings & Team Management ----------

def _create_staff_member(salon_id, *, actor: Staff, allow_owner: bool):
    try:
        target_salon = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return fail("Invalid salon ID", 404)
    salon = db.session.get(Salon, target_salon)
    if not salon or not salon.is_active:
        return fail("Salon not found", 404)

    data = request.get_json(silent=True) or {}
    creds = _validate_credentials(data)
    allowed_roles = TENANT_ROLES if allow_owner else ("manager", "receptionist", "staff")
    role = str(data.get("role", "staff")).strip().lower()
    if not creds or role not in allowed_roles:
        return fail(f"Provide valid email, password (10+ chars), and role in {allowed_roles}")

    member = Staff(
        salon_id=salon.id,
        email=creds[0],
        full_name=str(data.get("full_name", "")).strip()[:160],
        role=role,
    )
    try:
        db.session.add(member)
        db.session.flush()
        db.session.add(StaffCredential(staff_id=member.id, email=member.email, password_hash=hash_password(creds[1])))
        record_audit(
            "auth.staff.created",
            salon_id=salon.id,
            actor_staff_id=actor.id,
            actor_type="staff",
            entity_type="staff",
            entity_id=member.id,
            metadata={"email": member.email, "role": role},
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return fail("That email already has an account", 409)
    return jsonify({"id": str(member.id), "email": member.email, "role": member.role, "active": member.is_active}), 201


@auth.get("/api/salons/<salon_id>/settings")
def get_salon_settings(salon_id):
    actor = require_staff(salon_id, "owner", "manager")
    if not actor:
        return fail("Owner or manager access required", 403)
    salon = db.session.get(Salon, uuid.UUID(str(salon_id)))
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
    staff_rows = Staff.query.filter_by(salon_id=salon.id).order_by(Staff.created_at.asc()).all()
    opted_out_count = CustomerProfile.query.filter(
        CustomerProfile.salon_id == salon.id, CustomerProfile.opted_out_at.isnot(None)
    ).count()
    opted_in_count = CustomerProfile.query.filter(
        CustomerProfile.salon_id == salon.id,
        CustomerProfile.marketing_ok.is_(True),
        CustomerProfile.opted_out_at.is_(None),
    ).count()
    return jsonify(
        {
            "salon": {
                "id": str(salon.id),
                "name": salon.name,
                "timezone": salon.timezone,
                "cooldown_hours": salon.cooldown_hours,
                "latitude": salon.latitude,
                "longitude": salon.longitude,
                "geofence_radius_meters": salon.geofence_radius_meters,
                "birthday_emails_enabled": salon.birthday_emails_enabled,
                "winback_emails_enabled": salon.winback_emails_enabled,
                "winback_days": salon.winback_days,
                "email_from_name": salon.email_from_name or "",
                "reply_to_email": salon.reply_to_email or "",
                "privacy_policy_version": salon.privacy_policy_version,
            },
            "program": {
                "stamps_required": program.stamps_required,
                "reward_name": program.reward_name,
                "reward_validity_days": program.reward_validity_days,
                "referral_bonus_stamps": program.referral_bonus_stamps,
                "is_active": program.is_active,
            },
            "email_stats": {
                "opted_in": opted_in_count,
                "opted_out": opted_out_count,
                "smtp_configured": bool(current_app.config.get("SMTP_HOST")),
            },
            "staff": [
                {
                    "id": str(s.id),
                    "email": s.email,
                    "full_name": s.full_name,
                    "role": s.role,
                    "active": s.is_active,
                }
                for s in staff_rows
            ],
        }
    )


@auth.patch("/api/salons/<salon_id>/settings")
def update_salon_settings(salon_id):
    actor = require_staff(salon_id, "owner")
    if not actor:
        return fail(getattr(g, "auth_error", "Only the salon owner or platform admin can change settings"), 403)
    salon = db.session.get(Salon, uuid.UUID(str(salon_id)))
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
    data = request.get_json(silent=True) or {}
    changes = {}

    if "name" in data:
        name = str(data["name"]).strip()
        if not 0 < len(name) <= 160:
            return fail("Salon name must be 1-160 characters")
        salon.name = name
        changes["name"] = name
    if "timezone" in data:
        tz_name = str(data["timezone"]).strip()
        if not validate_timezone(tz_name):
            return fail("Invalid IANA timezone identifier")
        salon.timezone = tz_name
        changes["timezone"] = tz_name
    if "cooldown_hours" in data:
        val = data["cooldown_hours"]
        if type(val) is not int or not 0 <= val <= 168:
            return fail("cooldown_hours must be an integer between 0 and 168")
        salon.cooldown_hours = val
        changes["cooldown_hours"] = val
    if "latitude" in data or "longitude" in data:
        raw_lat = data.get("latitude", salon.latitude)
        raw_lng = data.get("longitude", salon.longitude)
        if raw_lat in (None, "") and raw_lng in (None, ""):
            salon.latitude = None
            salon.longitude = None
            changes["latitude"] = None
            changes["longitude"] = None
        else:
            coords = parse_coordinates(raw_lat, raw_lng)
            if not coords:
                return fail("Provide valid latitude (-90 to 90) and longitude (-180 to 180)")
            salon.latitude, salon.longitude = coords
            changes["latitude"] = salon.latitude
            changes["longitude"] = salon.longitude
    if "geofence_radius_meters" in data:
        val = data["geofence_radius_meters"]
        if type(val) is not int or not 10 <= val <= 5000:
            return fail("geofence_radius_meters must be an integer between 10 and 5000")
        salon.geofence_radius_meters = val
        changes["geofence_radius_meters"] = val
    if "birthday_emails_enabled" in data:
        salon.birthday_emails_enabled = bool(data["birthday_emails_enabled"])
        changes["birthday_emails_enabled"] = salon.birthday_emails_enabled
    if "winback_emails_enabled" in data:
        salon.winback_emails_enabled = bool(data["winback_emails_enabled"])
        changes["winback_emails_enabled"] = salon.winback_emails_enabled
    if "winback_days" in data:
        val = data["winback_days"]
        if type(val) is not int or not 1 <= val <= 365:
            return fail("winback_days must be an integer between 1 and 365")
        salon.winback_days = val
        changes["winback_days"] = val
    if "email_from_name" in data:
        salon.email_from_name = str(data["email_from_name"]).strip()[:120] or None
        changes["email_from_name"] = salon.email_from_name
    if "reply_to_email" in data:
        reply = str(data["reply_to_email"]).strip()[:255] or None
        if reply and "@" not in reply:
            return fail("Invalid reply_to_email")
        salon.reply_to_email = reply
        changes["reply_to_email"] = reply

    # Optional program fields in the same PATCH request
    if "stamps_required" in data:
        val = data["stamps_required"]
        if type(val) is not int or not 2 <= val <= 50:
            return fail("stamps_required must be an integer between 2 and 50")
        program.stamps_required = val
        changes["stamps_required"] = val
    if "reward_name" in data:
        val = str(data["reward_name"]).strip()
        if not 0 < len(val) <= 160:
            return fail("reward_name must be 1-160 characters")
        program.reward_name = val
        changes["reward_name"] = val
    if "reward_validity_days" in data:
        val = data["reward_validity_days"]
        if type(val) is not int or not 1 <= val <= 365:
            return fail("reward_validity_days must be an integer between 1 and 365")
        program.reward_validity_days = val
        changes["reward_validity_days"] = val
    if "referral_bonus_stamps" in data:
        val = data["referral_bonus_stamps"]
        if type(val) is not int or not 0 <= val <= 10:
            return fail("referral_bonus_stamps must be an integer between 0 and 10")
        program.referral_bonus_stamps = val
        changes["referral_bonus_stamps"] = val

    record_audit(
        "salon.settings_updated",
        salon_id=salon.id,
        actor_staff_id=actor.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata=changes,
    )
    db.session.commit()
    if "timezone" in changes:
        try:
            ensure_daily_qr(salon)
        except Exception:
            current_app.logger.warning("daily_qr_rotation_after_tz_change_failed")
    return jsonify({"ok": True, "updated": changes})


@auth.post("/api/salons/<salon_id>/staff")
def add_staff(salon_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return fail("Only the owner can add team members", 403)
    return _create_staff_member(salon_id, actor=owner, allow_owner=(owner.role == "platform_admin"))


@auth.get("/api/salons/<salon_id>/team")
def team(salon_id):
    owner = require_staff(salon_id, "owner", "manager")
    if not owner:
        return fail("Owner or manager access required", 403)
    sid = uuid.UUID(str(salon_id))
    program = LoyaltyProgram.query.filter_by(salon_id=sid).first()
    return jsonify(
        {
            "stamps_required": program.stamps_required,
            "reward_name": program.reward_name,
            "reward_validity_days": program.reward_validity_days,
            "referral_bonus_stamps": program.referral_bonus_stamps,
            "staff": [
                {"id": str(s.id), "email": s.email, "full_name": s.full_name, "role": s.role, "active": s.is_active}
                for s in Staff.query.filter_by(salon_id=sid).order_by(Staff.created_at.asc()).all()
            ],
        }
    )


@auth.post("/api/salons/<salon_id>/staff/<uuid:staff_id>/deactivate")
def deactivate(salon_id, staff_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return fail("Only the owner can remove team members", 403)
    member = db.session.get(Staff, staff_id)
    if not member or str(member.salon_id) != str(salon_id) or member.id == owner.id:
        return fail("Not allowed", 403)
    if member.role == "owner" and owner.role != "platform_admin":
        return fail("Cannot deactivate another owner", 403)
    now = utcnow()
    member.is_active = False
    RefreshToken.query.filter(RefreshToken.staff_id == member.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": now}, synchronize_session=False
    )
    record_audit(
        "auth.staff.deactivated",
        salon_id=member.salon_id,
        actor_staff_id=owner.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=member.id,
        metadata={"email": member.email, "role": member.role},
    )
    db.session.commit()
    return jsonify({"ok": True})


@auth.post("/api/salons/<salon_id>/program")
def program_settings(salon_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return fail("Only the owner can change rewards", 403)
    sid = uuid.UUID(str(salon_id))
    data = request.get_json(silent=True) or {}
    count = data.get("stamps_required")
    reward = str(data.get("reward_name", "")).strip()
    if type(count) is not int or not 2 <= count <= 50 or not 0 < len(reward) <= 160:
        return fail("Use 2 to 50 stamps and name the reward")
    program = LoyaltyProgram.query.filter_by(salon_id=sid).first()
    program.stamps_required = count
    program.reward_name = reward
    if "reward_validity_days" in data:
        days = data["reward_validity_days"]
        if type(days) is not int or not 1 <= days <= 365:
            return fail("reward_validity_days must be between 1 and 365")
        program.reward_validity_days = days
    if "referral_bonus_stamps" in data:
        bonus = data["referral_bonus_stamps"]
        if type(bonus) is not int or not 0 <= bonus <= 10:
            return fail("referral_bonus_stamps must be between 0 and 10")
        program.referral_bonus_stamps = bonus
    record_audit(
        "program.updated",
        salon_id=sid,
        actor_staff_id=owner.id,
        actor_type="staff",
        entity_type="loyalty_program",
        entity_id=program.id,
        metadata={
            "stamps_required": program.stamps_required,
            "reward_name": program.reward_name,
            "reward_validity_days": program.reward_validity_days,
            "referral_bonus_stamps": program.referral_bonus_stamps,
        },
    )
    db.session.commit()
    return jsonify({"ok": True})
