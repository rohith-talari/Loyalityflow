"""Isolated single-host admin API: Argon2id + TOTP 2FA + recovery codes + short sessions + audit + CSV exports.

Completely separated from owner/staff/customer cookies, JWT audiences, and tables.
Cross-salon data access runs exclusively through narrow SECURITY DEFINER PostgreSQL
functions verifying the active singleton `host_admins` record — never `app.mode` or BYPASSRLS.
"""
from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from flask import Blueprint, current_app, g, jsonify, make_response, request
from sqlalchemy import text

from .extensions import db
from .models import (
    Customer,
    HostAdmin,
    HostAdminAuditLog,
    HostAdminRecoveryCode,
    HostAdminSession,
    Salon,
    SalonSubscription,
    Staff,
    SubscriptionEvent,
    SubscriptionPayment,
    utcnow,
)
from .rate_limit import rate_limit
from .security import constant_time_equal, format_salon_code, hash_ip, new_token, token_hash, verify_password
from .subscriptions import (
    effective_subscription_status,
    reconcile_pending_orders,
)
from .totp import (
    build_otpauth_uri,
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    verify_totp,
)

host_admin = Blueprint("host_admin", __name__)

ACCESS_COOKIE = "lfh_access"
REFRESH_COOKIE = "lfh_refresh"
CSRF_COOKIE = "lfh_csrf"
STATE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


def _is_pg() -> bool:
    return db.engine.dialect.name == "postgresql"


def _totp_enc_key() -> str:
    cfg = current_app.config
    return str(cfg.get("HOST_ADMIN_TOTP_KEY") or cfg["SECRET_KEY"])


def _jwt_aud() -> str:
    return str(current_app.config.get("HOST_ADMIN_JWT_AUDIENCE", "loyaltyflow-host-admin"))


def _access_ttl() -> int:
    return int(current_app.config.get("HOST_ADMIN_ACCESS_TTL_SECONDS", 900))  # 15 min


def _session_ttl() -> int:
    return int(current_app.config.get("HOST_ADMIN_SESSION_TTL_SECONDS", 7200))  # 2 hr max


def _client_ip_hash() -> str | None:
    return hash_ip(request.remote_addr, current_app.config["SECRET_KEY"])


def _ua() -> str:
    return str(request.headers.get("User-Agent") or "")[:240]


def _csv_cell(value) -> str:
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _audit(action: str, *, target_salon_id=None, metadata: dict | None = None) -> None:
    now = utcnow()
    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_audit(:act, :sid, :meta, :iph, :ua, :now)"),
            {
                "act": action,
                "sid": str(target_salon_id) if target_salon_id else None,
                "meta": json.dumps(metadata or {}),
                "iph": _client_ip_hash(),
                "ua": _ua(),
                "now": now,
            },
        )
        return
    db.session.add(
        HostAdminAuditLog(
            id=uuid.uuid4(),
            action=action[:80],
            target_salon_id=uuid.UUID(str(target_salon_id)) if target_salon_id else None,
            metadata_json=metadata or {},
            ip_hash=_client_ip_hash(),
            user_agent=_ua(),
            created_at=now,
        )
    )


def _get_host_row() -> dict | None:
    if _is_pg():
        row = db.session.execute(text("SELECT * FROM lf_host_get()")).mappings().first()
        return dict(row) if row else None
    h = db.session.get(HostAdmin, "host")
    if not h:
        return None
    return {
        "id": h.id,
        "email": h.email,
        "password_hash": h.password_hash,
        "totp_secret_enc": h.totp_secret_enc,
        "totp_enabled_at": h.totp_enabled_at,
        "last_totp_step": h.last_totp_step,
        "failed_attempts": h.failed_attempts,
        "locked_until": h.locked_until,
    }


def _set_host_lock_state(*, failed_attempts: int, locked_until: datetime | None) -> None:
    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_set_lock(:fa, :lu)"),
            {"fa": failed_attempts, "lu": locked_until},
        )
    else:
        h = db.session.get(HostAdmin, "host")
        if h:
            h.failed_attempts = failed_attempts
            h.locked_until = locked_until
    db.session.commit()


def _save_totp_state(*, secret_enc: str | None = None, enabled_at: datetime | None = None, last_step: int | None = None) -> None:
    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_save_totp(:sec, :en, :step)"),
            {"sec": secret_enc, "en": enabled_at, "step": last_step},
        )
    else:
        h = db.session.get(HostAdmin, "host")
        if h:
            if secret_enc is not None:
                h.totp_secret_enc = secret_enc
            if enabled_at is not None:
                h.totp_enabled_at = enabled_at
            if last_step is not None:
                h.last_totp_step = last_step
    db.session.commit()


def _replace_recovery_codes(hashes: list[str]) -> None:
    now = utcnow()
    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_replace_recovery_codes(:hashes, :now)"),
            {"hashes": hashes, "now": now},
        )
    else:
        HostAdminRecoveryCode.query.delete(synchronize_session=False)
        for ch in hashes:
            db.session.add(HostAdminRecoveryCode(id=uuid.uuid4(), code_hash=ch, created_at=now))
    db.session.commit()


def _consume_recovery_code(code_hash: str) -> bool:
    now = utcnow()
    if _is_pg():
        ok = bool(db.session.execute(text("SELECT lf_host_consume_recovery_code(:h, :now)"), {"h": code_hash, "now": now}).scalar())
        db.session.commit()
        return ok
    row = HostAdminRecoveryCode.query.filter_by(code_hash=code_hash, used_at=None).first()
    if not row:
        return False
    row.used_at = now
    db.session.commit()
    return True


def _issue_mfa_challenge(email: str, mode: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "host",
            "email": email,
            "mode": mode,  # "setup" | "verify"
            "typ": "host_mfa",
            "iss": current_app.config["JWT_ISSUER"],
            "aud": _jwt_aud(),
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        current_app.config["JWT_SECRET_KEY"],
        algorithm="HS256",
    )


def _decode_mfa_challenge(token: str, expected_mode: str | None = None) -> dict | None:
    try:
        data = jwt.decode(
            token,
            current_app.config["JWT_SECRET_KEY"],
            algorithms=["HS256"],
            audience=_jwt_aud(),
            issuer=current_app.config["JWT_ISSUER"],
        )
        if data.get("typ") != "host_mfa" or data.get("sub") != "host":
            return None
        if expected_mode and data.get("mode") != expected_mode:
            return None
        return data
    except jwt.PyJWTError:
        return None


def _issue_session_cookies(email: str, *, existing_session_id: uuid.UUID | None = None, status: int = 200, extra: dict | None = None):
    now = datetime.now(timezone.utc)
    sid = existing_session_id or uuid.uuid4()
    jti = uuid.uuid4().hex
    refresh_raw = new_token(32)
    refresh_hash = token_hash(refresh_raw)
    expires_at = now + timedelta(seconds=_session_ttl())

    if _is_pg():
        db.session.execute(
            text("SELECT lf_host_create_session(:sid, :jti, :rhash, :exp, :iph, :ua, :now)"),
            {
                "sid": sid,
                "jti": jti,
                "rhash": refresh_hash,
                "exp": expires_at,
                "iph": _client_ip_hash(),
                "ua": _ua(),
                "now": now,
            },
        )
    else:
        if existing_session_id:
            old = db.session.get(HostAdminSession, existing_session_id)
            if old:
                old.revoked_at = now
                sid = uuid.uuid4()
        db.session.add(
            HostAdminSession(
                id=sid,
                jti=jti,
                refresh_hash=refresh_hash,
                expires_at=expires_at,
                ip_hash=_client_ip_hash(),
                user_agent=_ua(),
                created_at=now,
            )
        )
    db.session.commit()

    access_jwt = jwt.encode(
        {
            "sub": "host",
            "email": email,
            "sid": str(sid),
            "jti": jti,
            "typ": "host_access",
            "iss": current_app.config["JWT_ISSUER"],
            "aud": _jwt_aud(),
            "iat": now,
            "exp": now + timedelta(seconds=_access_ttl()),
        },
        current_app.config["JWT_SECRET_KEY"],
        algorithm="HS256",
    )
    csrf_token = new_token(18)
    body = {
        "ok": True,
        "email": email,
        "session_expires_at": expires_at.isoformat(),
        "csrf_token": csrf_token,
        **(extra or {}),
    }
    resp = make_response(jsonify(body), status)
    cookie_kw = {
        "secure": current_app.config["COOKIE_SECURE"],
        "samesite": current_app.config["COOKIE_SAMESITE"],
        "domain": current_app.config["COOKIE_DOMAIN"],
        "path": "/",
    }
    resp.set_cookie(ACCESS_COOKIE, access_jwt, max_age=_access_ttl(), httponly=True, **cookie_kw)
    resp.set_cookie(REFRESH_COOKIE, refresh_raw, max_age=_session_ttl(), httponly=True, **cookie_kw)
    resp.set_cookie(CSRF_COOKIE, csrf_token, max_age=_session_ttl(), httponly=False, **cookie_kw)
    return resp


def _clear_host_cookies(resp):
    for name in (ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE):
        resp.delete_cookie(name, path="/", domain=current_app.config["COOKIE_DOMAIN"])
    return resp


def _verify_host_csrf() -> bool:
    if request.method not in STATE_METHODS:
        return True
    cookie_tok = request.cookies.get(CSRF_COOKIE) or ""
    header_tok = request.headers.get("X-CSRF-Token") or ""
    return bool(cookie_tok and header_tok and constant_time_equal(cookie_tok, header_tok))


def _require_host_session(*, enforce_csrf: bool = True) -> dict | None:
    """Strictly verify isolated host-admin JWT + active DB session + CSRF (refuses owners/customers)."""
    raw = request.cookies.get(ACCESS_COOKIE)
    if not raw:
        authz = request.headers.get("Authorization", "")
        if authz.startswith("Bearer "):
            raw = authz[7:].strip()
    if not raw:
        g.host_auth_error = "Host admin authentication required"
        return None
    try:
        claims = jwt.decode(
            raw,
            current_app.config["JWT_SECRET_KEY"],
            algorithms=["HS256"],
            audience=_jwt_aud(),
            issuer=current_app.config["JWT_ISSUER"],
        )
    except jwt.PyJWTError:
        g.host_auth_error = "Invalid or expired host session"
        return None
    if claims.get("typ") != "host_access" or claims.get("sub") != "host":
        g.host_auth_error = "Forbidden"
        return None
    if not request.headers.get("Authorization") and enforce_csrf and not _verify_host_csrf():
        g.host_auth_error = "CSRF validation failed"
        return None
    sid_str = claims.get("sid")
    try:
        sid = uuid.UUID(str(sid_str))
    except ValueError:
        g.host_auth_error = "Invalid session"
        return None

    now = datetime.now(timezone.utc)
    if _is_pg():
        active = bool(db.session.execute(text("SELECT lf_host_session_active(:sid, :now)"), {"sid": sid, "now": now}).scalar())
    else:
        s = db.session.get(HostAdminSession, sid)
        exp = s.expires_at if s else None
        if exp and exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        active = bool(s and s.revoked_at is None and exp and exp > now)
    if not active:
        g.host_auth_error = "Host session revoked or expired"
        return None
    return {"email": claims["email"], "sid": sid}


def _fail_auth():
    err = getattr(g, "host_auth_error", "Host admin authentication required")
    status = 403 if "CSRF" in err else 401
    return jsonify({"error": err}), status


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _fetch_admin_salons(*, session_id: uuid.UUID | None = None, q: str = "", status_filter: str = "", plan_filter: str = "") -> list[dict]:
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_salons(:sid, :now)"),
            {"sid": session_id, "now": utcnow()},
        ).mappings().all()
        items = [dict(r) for r in rows]
    else:
        salons = Salon.query.order_by(Salon.created_at.desc()).all()
        items = []
        for sal in salons:
            owner = (
                Staff.query.filter_by(salon_id=sal.id, role="owner", is_active=True)
                .order_by(Staff.created_at.asc())
                .first()
            )
            sub = db.session.get(SalonSubscription, sal.id)
            pays = SubscriptionPayment.query.filter_by(salon_id=sal.id).all()
            cap_total = sum(int(p.amount_paise) for p in pays if p.status == "captured")
            cap_count = sum(1 for p in pays if p.status == "captured")
            rev_count = sum(1 for p in pays if p.needs_review)
            members = Customer.query.filter_by(salon_id=sal.id).count()
            items.append(
                {
                    "id": sal.id,
                    "name": sal.name,
                    "address": sal.address,
                    "salon_email": sal.email,
                    "owner_email": owner.email if owner else None,
                    "owner_name": owner.full_name if owner else None,
                    "timezone": sal.timezone,
                    "is_active": sal.is_active,
                    "email_verified": bool(sal.email_verified_at),
                    "members": members,
                    "created_at": sal.created_at,
                    "plan": sub.plan if sub else "free",
                    "raw_status": sub.status if sub else "free",
                    "starts_at": sub.starts_at if sub else None,
                    "expires_at": sub.expires_at if sub else None,
                    "revoked_at": sub.revoked_at if sub else None,
                    "revoke_reason": sub.revoke_reason if sub else None,
                    "paid_total_paise": cap_total,
                    "paid_count": cap_count,
                    "needs_review_count": rev_count,
                }
            )

    now = utcnow()
    out = []
    ql = q.strip().lower()
    sf = status_filter.strip().lower()
    pf = plan_filter.strip().lower()
    for r in items:
        dummy = SalonSubscription(status=r["raw_status"] or "free", expires_at=r["expires_at"])
        eff = effective_subscription_status(dummy, now=now)
        plan = r["plan"] or "free"
        if sf and eff != sf:
            continue
        if pf and plan != pf:
            continue
        scode = format_salon_code(r["id"])
        if ql:
            hay = " ".join(
                str(x or "")
                for x in (r["name"], r["owner_email"], r["salon_email"], scode, r["address"])
            ).lower()
            if ql not in hay:
                continue
        out.append(
            {
                "id": str(r["id"]),
                "salon_code": scode,
                "name": r["name"],
                "address": r["address"] or "",
                "salon_email": r["salon_email"] or "",
                "owner_email": r["owner_email"] or "",
                "owner_name": r["owner_name"] or "",
                "timezone": r["timezone"],
                "is_active": bool(r["is_active"]),
                "email_verified": bool(r["email_verified"]),
                "members": int(r["members"] or 0),
                "plan": plan,
                "status": eff,
                "starts_at": _as_utc(r["starts_at"]).isoformat() if r["starts_at"] else None,
                "expires_at": _as_utc(r["expires_at"]).isoformat() if r["expires_at"] else None,
                "revoked_at": _as_utc(r["revoked_at"]).isoformat() if r["revoked_at"] else None,
                "revoke_reason": r["revoke_reason"],
                "paid_total_paise": int(r["paid_total_paise"] or 0),
                "paid_count": int(r["paid_count"] or 0),
                "needs_review_count": int(r["needs_review_count"] or 0),
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
        )
    return out


# ---------- Host Admin Authentication (NO signup endpoint exists) ----------

@host_admin.post("/api/host-admin/auth/login")
@rate_limit(6, 900, prefix="host_login_ip")
def host_login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "")
    host = _get_host_row()
    now = utcnow()

    if not host or not constant_time_equal(email, host["email"].lower()):
        _audit("host.login_failed", metadata={"reason": "bad_email"})
        db.session.commit()
        return jsonify({"error": "Invalid credentials"}), 401

    locked_until = _as_utc(host["locked_until"])
    if locked_until and locked_until > now:
        return jsonify({"error": "Account temporarily locked due to repeated failures. Try again later."}), 429

    ok, _ = verify_password(host["password_hash"], password)
    if not ok:
        attempts = int(host["failed_attempts"] or 0) + 1
        lock = (now + timedelta(minutes=LOCKOUT_MINUTES)) if attempts >= MAX_FAILED_ATTEMPTS else None
        _set_host_lock_state(failed_attempts=attempts, locked_until=lock)
        _audit("host.login_failed", metadata={"reason": "bad_password", "attempts": attempts})
        db.session.commit()
        return jsonify({"error": "Invalid credentials"}), 401

    _set_host_lock_state(failed_attempts=0, locked_until=None)
    if not host["totp_enabled_at"]:
        return jsonify(
            {
                "mfa_required": True,
                "mfa_setup_required": True,
                "challenge_token": _issue_mfa_challenge(host["email"], "setup"),
            }
        )
    return jsonify(
        {
            "mfa_required": True,
            "mfa_setup_required": False,
            "challenge_token": _issue_mfa_challenge(host["email"], "verify"),
        }
    )


@host_admin.post("/api/host-admin/auth/totp/setup")
@rate_limit(10, 900, prefix="host_totp_setup")
def host_totp_setup():
    data = request.get_json(silent=True) or {}
    claims = _decode_mfa_challenge(str(data.get("challenge_token") or ""), "setup")
    if not claims:
        return jsonify({"error": "Invalid or expired setup challenge"}), 401
    host = _get_host_row()
    if not host or host["totp_enabled_at"]:
        return jsonify({"error": "2FA is already enabled"}), 409
    secret = generate_totp_secret()
    _save_totp_state(secret_enc=encrypt_totp_secret(secret, _totp_enc_key()))
    uri = build_otpauth_uri(secret_b32=secret, email=host["email"])
    return jsonify({"secret": secret, "otpauth_uri": uri})


@host_admin.post("/api/host-admin/auth/totp/confirm")
@rate_limit(10, 900, prefix="host_totp_confirm")
def host_totp_confirm():
    data = request.get_json(silent=True) or {}
    claims = _decode_mfa_challenge(str(data.get("challenge_token") or ""), "setup")
    if not claims:
        return jsonify({"error": "Invalid or expired setup challenge"}), 401
    host = _get_host_row()
    if not host or not host["totp_secret_enc"]:
        return jsonify({"error": "Run TOTP setup first"}), 400
    secret = decrypt_totp_secret(host["totp_secret_enc"], _totp_enc_key())
    if not secret:
        return jsonify({"error": "Stored 2FA secret could not be decrypted"}), 500
    step = verify_totp(secret, str(data.get("code") or ""))
    if step is None:
        return jsonify({"error": "Invalid authenticator code"}), 401

    now = utcnow()
    recovery = generate_recovery_codes(10)
    hashes = [hash_recovery_code(c, current_app.config["SECRET_KEY"]) for c in recovery]
    _save_totp_state(enabled_at=now, last_step=step)
    _replace_recovery_codes(hashes)
    _audit("host.totp_enabled", metadata={"email": host["email"]})
    db.session.commit()
    return _issue_session_cookies(host["email"], extra={"recovery_codes": recovery})


@host_admin.post("/api/host-admin/auth/verify-2fa")
@rate_limit(8, 900, prefix="host_2fa_verify")
def host_verify_2fa():
    data = request.get_json(silent=True) or {}
    claims = _decode_mfa_challenge(str(data.get("challenge_token") or ""), "verify")
    if not claims:
        return jsonify({"error": "Invalid or expired 2FA challenge"}), 401
    host = _get_host_row()
    if not host or not host["totp_enabled_at"] or not host["totp_secret_enc"]:
        return jsonify({"error": "2FA is not configured"}), 400
    now = utcnow()
    locked_until = _as_utc(host["locked_until"])
    if locked_until and locked_until > now:
        return jsonify({"error": "Account temporarily locked. Try again later."}), 429

    code = str(data.get("code") or "").strip()
    recovery_code = str(data.get("recovery_code") or "").strip()

    used_recovery = False
    if recovery_code:
        rh = hash_recovery_code(recovery_code, current_app.config["SECRET_KEY"])
        if not _consume_recovery_code(rh):
            attempts = int(host["failed_attempts"] or 0) + 1
            lock = (now + timedelta(minutes=LOCKOUT_MINUTES)) if attempts >= MAX_FAILED_ATTEMPTS else None
            _set_host_lock_state(failed_attempts=attempts, locked_until=lock)
            _audit("host.2fa_failed", metadata={"method": "recovery"})
            db.session.commit()
            return jsonify({"error": "Invalid or already used recovery code"}), 401
        used_recovery = True
    else:
        secret = decrypt_totp_secret(host["totp_secret_enc"], _totp_enc_key())
        if not secret:
            return jsonify({"error": "Stored 2FA secret could not be decrypted"}), 500
        step = verify_totp(secret, code, last_used_step=host["last_totp_step"])
        if step is None:
            attempts = int(host["failed_attempts"] or 0) + 1
            lock = (now + timedelta(minutes=LOCKOUT_MINUTES)) if attempts >= MAX_FAILED_ATTEMPTS else None
            _set_host_lock_state(failed_attempts=attempts, locked_until=lock)
            _audit("host.2fa_failed", metadata={"method": "totp"})
            db.session.commit()
            return jsonify({"error": "Invalid authenticator code"}), 401
        _save_totp_state(last_step=step)

    _set_host_lock_state(failed_attempts=0, locked_until=None)
    _audit("host.login_ok", metadata={"used_recovery": used_recovery})
    db.session.commit()
    return _issue_session_cookies(host["email"], extra={"used_recovery": used_recovery})


@host_admin.post("/api/host-admin/auth/refresh")
@rate_limit(20, 300, prefix="host_refresh")
def host_refresh():
    raw_ref = request.cookies.get(REFRESH_COOKIE)
    if not raw_ref or not _verify_host_csrf():
        return jsonify({"error": "Refresh unauthorized"}), 401
    rhash = token_hash(raw_ref)
    now = datetime.now(timezone.utc)
    if _is_pg():
        row = db.session.execute(
            text("SELECT id, expires_at, revoked_at FROM lf_host_find_refresh(:h)"),
            {"h": rhash},
        ).mappings().first()
    else:
        s = HostAdminSession.query.filter_by(refresh_hash=rhash).first()
        row = {"id": s.id, "expires_at": s.expires_at, "revoked_at": s.revoked_at} if s else None
    if not row or row["revoked_at"] is not None or _as_utc(row["expires_at"]) <= now:
        resp = make_response(jsonify({"error": "Session expired"}), 401)
        return _clear_host_cookies(resp)
    host = _get_host_row()
    if not host:
        return jsonify({"error": "Host account missing"}), 401
    return _issue_session_cookies(host["email"], existing_session_id=row["id"])


@host_admin.post("/api/host-admin/auth/logout")
def host_logout():
    raw_ref = request.cookies.get(REFRESH_COOKIE)
    now = utcnow()
    if raw_ref:
        rhash = token_hash(raw_ref)
        if _is_pg():
            db.session.execute(text("SELECT lf_host_revoke_refresh(:h, :now)"), {"h": rhash, "now": now})
        else:
            HostAdminSession.query.filter_by(refresh_hash=rhash, revoked_at=None).update({"revoked_at": now})
        _audit("host.logout")
        db.session.commit()
    resp = make_response(jsonify({"ok": True}))
    return _clear_host_cookies(resp)


@host_admin.get("/api/host-admin/auth/me")
def host_me():
    sess = _require_host_session(enforce_csrf=False)
    if not sess:
        return _fail_auth()
    csrf = request.cookies.get(CSRF_COOKIE) or new_token(18)
    resp = make_response(jsonify({"email": sess["email"], "role": "host", "csrf_token": csrf}))
    if not request.cookies.get(CSRF_COOKIE):
        resp.set_cookie(
            CSRF_COOKIE,
            csrf,
            max_age=_session_ttl(),
            httponly=False,
            secure=current_app.config["COOKIE_SECURE"],
            samesite=current_app.config["COOKIE_SAMESITE"],
            domain=current_app.config["COOKIE_DOMAIN"],
            path="/",
        )
    return resp


# ---------- Salons & Subscription Management ----------

@host_admin.get("/api/host-admin/salons")
def host_list_salons():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    q = str(request.args.get("q") or "")
    status = str(request.args.get("status") or "")
    plan = str(request.args.get("plan") or "")
    try:
        page = max(1, int(request.args.get("page") or 1))
    except (ValueError, TypeError):
        page = 1
    try:
        page_size = max(1, min(100, int(request.args.get("page_size") or 25)))
    except (ValueError, TypeError):
        page_size = 25

    all_items = _fetch_admin_salons(session_id=sess["sid"], q=q, status_filter=status, plan_filter=plan)
    total = len(all_items)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)
    start = (page - 1) * page_size
    items = all_items[start : start + page_size]
    return jsonify(
        {
            "items": items,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
            },
            "summary": {
                "total": total,
                "active": sum(1 for x in all_items if x["status"] == "active"),
                "free": sum(1 for x in all_items if x["status"] == "free"),
                "expired": sum(1 for x in all_items if x["status"] == "expired"),
                "revoked": sum(1 for x in all_items if x["status"] == "revoked"),
                "needs_review": sum(x["needs_review_count"] for x in all_items),
                "total_revenue_paise": sum(x["paid_total_paise"] for x in all_items),
            },
            "pricing": {
                "amount_paise": int(current_app.config.get("PREMIUM_PRICE_PAISE", 49900)),
                "period_days": int(current_app.config.get("PREMIUM_PERIOD_DAYS", 30)),
            },
        }
    )


@host_admin.get("/api/host-admin/salons/<salon_id>")
def host_salon_detail(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    try:
        sid = uuid.UUID(str(salon_id))
    except ValueError:
        return jsonify({"error": "Invalid salon ID"}), 400
    all_rows = _fetch_admin_salons(session_id=sess["sid"])
    salon = next((x for x in all_rows if x["id"] == str(sid)), None)
    if not salon:
        return jsonify({"error": "Salon not found"}), 404
    if _is_pg():
        now = utcnow()
        events = [
            {
                "id": str(r["id"]),
                "event_type": r["event_type"],
                "actor_type": r["actor_type"],
                "reason": r["reason"],
                "metadata": r["metadata_json"],
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in db.session.execute(
                text("SELECT * FROM lf_host_salon_events(:sess, :sid, :now)"),
                {"sess": sess["sid"], "sid": sid, "now": now},
            ).mappings().all()
        ]
        payments = [
            {
                "id": str(r["id"]),
                "razorpay_order_id": r["razorpay_order_id"],
                "razorpay_payment_id": r["razorpay_payment_id"],
                "razorpay_refund_id": r["razorpay_refund_id"],
                "amount_paise": int(r["amount_paise"]),
                "currency": r["currency"],
                "period_days": int(r["period_days"]),
                "status": r["status"],
                "needs_review": bool(r["needs_review"]),
                "error_code": r["error_code"],
                "captured_at": _as_utc(r["captured_at"]).isoformat() if r["captured_at"] else None,
                "refunded_at": _as_utc(r["refunded_at"]).isoformat() if r["refunded_at"] else None,
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in db.session.execute(
                text("SELECT * FROM lf_host_salon_payments(:sess, :sid, :now)"),
                {"sess": sess["sid"], "sid": sid, "now": now},
            ).mappings().all()
        ]
    else:
        events = [
            {
                "id": str(e.id),
                "event_type": e.event_type,
                "actor_type": e.actor_type,
                "reason": e.reason,
                "metadata": e.metadata_json,
                "created_at": _as_utc(e.created_at).isoformat() if e.created_at else None,
            }
            for e in SubscriptionEvent.query.filter_by(salon_id=sid)
            .order_by(SubscriptionEvent.created_at.desc())
            .limit(50)
            .all()
        ]
        payments = [
            {
                "id": str(p.id),
                "razorpay_order_id": p.razorpay_order_id,
                "razorpay_payment_id": p.razorpay_payment_id,
                "razorpay_refund_id": p.razorpay_refund_id,
                "amount_paise": int(p.amount_paise),
                "currency": p.currency,
                "period_days": int(p.period_days),
                "status": p.status,
                "needs_review": bool(p.needs_review),
                "error_code": p.error_code,
                "captured_at": _as_utc(p.captured_at).isoformat() if p.captured_at else None,
                "refunded_at": _as_utc(p.refunded_at).isoformat() if p.refunded_at else None,
                "created_at": _as_utc(p.created_at).isoformat() if p.created_at else None,
            }
            for p in SubscriptionPayment.query.filter_by(salon_id=sid)
            .order_by(SubscriptionPayment.created_at.desc())
            .limit(50)
            .all()
        ]
    quotas = None
    if _is_pg():
        qrow = db.session.execute(
            text("SELECT * FROM lf_host_salon_quotas(:sess, :sid, :now)"),
            {"sess": sess["sid"], "sid": sid, "now": utcnow()},
        ).mappings().first()
        if qrow:
            quotas = {
                "daily_email_limit": int(qrow["daily_email_limit"]),
                "daily_sms_limit": int(qrow["daily_sms_limit"]),
                "email_sent_today": int(qrow["email_sent_today"]),
                "sms_sent_today": int(qrow["sms_sent_today"]),
            }
    else:
        from .email_provider import salon_marketing_emails_sent_today
        from .sms import salon_marketing_sms_sent_today

        sal_obj = db.session.get(Salon, sid)
        if sal_obj:
            quotas = {
                "daily_email_limit": int(sal_obj.daily_email_limit if sal_obj.daily_email_limit is not None else 100),
                "daily_sms_limit": int(sal_obj.daily_sms_limit if sal_obj.daily_sms_limit is not None else 50),
                "email_sent_today": salon_marketing_emails_sent_today(sid),
                "sms_sent_today": salon_marketing_sms_sent_today(sid),
            }
    return jsonify({"salon": salon, "quotas": quotas, "events": events, "payments": payments})


@host_admin.patch("/api/host-admin/salons/<salon_id>/quotas")
def host_update_salon_quotas(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    try:
        sid = uuid.UUID(str(salon_id))
    except ValueError:
        return jsonify({"error": "Invalid salon ID"}), 400
    data = request.get_json(silent=True) or {}
    email_limit = data.get("daily_email_limit")
    sms_limit = data.get("daily_sms_limit")
    if type(email_limit) is not int or not 0 <= email_limit <= 50000:
        return jsonify({"error": "daily_email_limit must be an integer between 0 and 50000"}), 400
    if type(sms_limit) is not int or not 0 <= sms_limit <= 50000:
        return jsonify({"error": "daily_sms_limit must be an integer between 0 and 50000"}), 400
    now = utcnow()
    if _is_pg():
        row = db.session.execute(
            text("SELECT * FROM lf_host_update_salon_quotas(:sess, :sid, :el, :sl, :now)"),
            {"sess": sess["sid"], "sid": sid, "el": email_limit, "sl": sms_limit, "now": now},
        ).mappings().first()
        if not row:
            return jsonify({"error": "Salon not found"}), 404
        db.session.execute(
            text("SELECT lf_host_audit(:act, :sid, CAST(:meta AS jsonb), :iph, :ua, :now)"),
            {
                "act": "salon.quotas_updated",
                "sid": str(sid),
                "meta": json.dumps({"daily_email_limit": email_limit, "daily_sms_limit": sms_limit}),
                "iph": _client_ip_hash(),
                "ua": _ua(),
                "now": now,
            },
        )
        db.session.commit()
    else:
        sal_obj = db.session.get(Salon, sid)
        if not sal_obj:
            return jsonify({"error": "Salon not found"}), 404
        sal_obj.daily_email_limit = email_limit
        sal_obj.daily_sms_limit = sms_limit
        db.session.add(
            HostAdminAuditLog(
                action="salon.quotas_updated",
                target_salon_id=sid,
                metadata_json={"daily_email_limit": email_limit, "daily_sms_limit": sms_limit},
                ip_hash=_client_ip_hash(),
                user_agent=_ua(),
                created_at=now,
            )
        )
        db.session.commit()
    return jsonify({"ok": True, "daily_email_limit": email_limit, "daily_sms_limit": sms_limit})


@host_admin.post("/api/host-admin/salons/<salon_id>/subscription")
def host_update_subscription(salon_id):
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    try:
        sid = uuid.UUID(str(salon_id))
    except ValueError:
        return jsonify({"error": "Invalid salon ID"}), 400
    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "").strip().lower()
    reason = str(data.get("reason") or "").strip()
    confirmed = data.get("confirmed") is True
    days = data.get("days", int(current_app.config.get("PREMIUM_PERIOD_DAYS", 30)))

    if action not in ("grant", "extend", "revoke", "restore"):
        return jsonify({"error": "action must be grant, extend, revoke, or restore"}), 400
    if not confirmed:
        return jsonify({"error": "Confirmation is required before changing subscription status"}), 400
    if len(reason) < 3 or len(reason) > 300:
        return jsonify({"error": "Provide a clear reason (3–300 characters)"}), 400
    if action in ("grant", "extend", "restore"):
        if type(days) is not int or not 1 <= days <= 3650:
            return jsonify({"error": "days must be an integer between 1 and 3650"}), 400

    now = utcnow()
    if _is_pg():
        row = db.session.execute(
            text("SELECT * FROM lf_host_mutate_subscription(:sess, :sid, :act, :days, :reason, :now)"),
            {"sess": sess["sid"], "sid": sid, "act": action, "days": int(days or 0), "reason": reason, "now": now},
        ).mappings().first()
        if not row:
            return jsonify({"error": "Salon not found"}), 404
        result = {
            "plan": row["plan"],
            "status": row["status"],
            "expires_at": _as_utc(row["expires_at"]).isoformat() if row["expires_at"] else None,
        }
    else:
        salon = db.session.get(Salon, sid)
        if not salon:
            return jsonify({"error": "Salon not found"}), 404
        sub = db.session.get(SalonSubscription, sid)
        if not sub:
            sub = SalonSubscription(salon_id=sid, plan="free", status="free")
            db.session.add(sub)
            db.session.flush()
        if action == "grant":
            sub.plan = "premium"
            sub.status = "active"
            sub.starts_at = sub.starts_at or now
            sub.expires_at = now + timedelta(days=days)
            sub.revoked_at = None
            sub.revoke_reason = None
        elif action == "extend":
            cur_exp = _as_utc(sub.expires_at)
            base = cur_exp if (sub.status == "active" and cur_exp and cur_exp > now) else now
            sub.plan = "premium"
            sub.status = "active"
            sub.starts_at = sub.starts_at or now
            sub.expires_at = base + timedelta(days=days)
        elif action == "revoke":
            sub.status = "revoked"
            sub.revoked_at = now
            sub.revoke_reason = reason
        elif action == "restore":
            cur_exp = _as_utc(sub.expires_at)
            sub.plan = "premium"
            sub.status = "active"
            sub.revoked_at = None
            sub.revoke_reason = None
            if not cur_exp or cur_exp <= now:
                sub.expires_at = now + timedelta(days=days)
        sub.updated_by_host_at = now
        sub.updated_at = now
        db.session.add(
            SubscriptionEvent(
                id=uuid.uuid4(),
                salon_id=sid,
                event_type=f"host_{action}",
                actor_type="host",
                reason=reason,
                metadata_json={"days": days if action != "revoke" else None, "expires_at": sub.expires_at.isoformat() if sub.expires_at else None},
                created_at=now,
            )
        )
        result = {
            "plan": sub.plan,
            "status": sub.status,
            "expires_at": _as_utc(sub.expires_at).isoformat() if sub.expires_at else None,
        }
    _audit(f"subscription.{action}", target_salon_id=sid, metadata={"reason": reason, "days": days if action != "revoke" else None})
    db.session.commit()
    return jsonify({"ok": True, "subscription": result})


@host_admin.post("/api/host-admin/payments/reconcile")
def host_reconcile_payments():
    if not _require_host_session():
        return _fail_auth()
    stats = reconcile_pending_orders(limit=50)
    _audit("payments.reconciled", metadata=stats)
    db.session.commit()
    return jsonify({"ok": True, **stats})


@host_admin.get("/api/host-admin/audit")
def host_audit_list():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    if _is_pg():
        rows = db.session.execute(
            text("SELECT * FROM lf_host_list_audit(:sess, 100, :now)"),
            {"sess": sess["sid"], "now": utcnow()},
        ).mappings().all()
        items = [
            {
                "id": str(r["id"]),
                "action": r["action"],
                "target_salon_id": str(r["target_salon_id"]) if r["target_salon_id"] else None,
                "metadata": r["metadata_json"],
                "created_at": _as_utc(r["created_at"]).isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    else:
        items = [
            {
                "id": str(a.id),
                "action": a.action,
                "target_salon_id": str(a.target_salon_id) if a.target_salon_id else None,
                "metadata": a.metadata_json,
                "created_at": _as_utc(a.created_at).isoformat() if a.created_at else None,
            }
            for a in HostAdminAuditLog.query.order_by(HostAdminAuditLog.created_at.desc()).limit(100).all()
        ]
    return jsonify({"items": items})


# ---------- On-Demand In-Memory CSV Exports (NO disk writes, NO secrets/cards) ----------

def _csv_response(filename: str, headers: list[str], rows: list[list]):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_cell(v) for v in row])
    resp = make_response(buf.getvalue())
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@host_admin.get("/api/host-admin/exports/salons.csv")
def export_salons_csv():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    items = _fetch_admin_salons(session_id=sess["sid"])
    _audit("export.salons_csv", metadata={"row_count": len(items)})
    db.session.commit()
    return _csv_response(
        "salons.csv",
        ["salon_id", "salon_code", "salon_name", "owner_name", "owner_email", "salon_email", "email_verified", "address", "timezone", "members", "is_active", "joined_at"],
        [
            [x["id"], x["salon_code"], x["name"], x["owner_name"], x["owner_email"], x["salon_email"], x["email_verified"], x["address"], x["timezone"], x["members"], x["is_active"], x["created_at"]]
            for x in items
        ],
    )


@host_admin.get("/api/host-admin/exports/subscriptions.csv")
def export_subscriptions_csv():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    items = _fetch_admin_salons(session_id=sess["sid"])
    _audit("export.subscriptions_csv", metadata={"row_count": len(items)})
    db.session.commit()
    return _csv_response(
        "subscriptions.csv",
        ["salon_id", "salon_code", "salon_name", "owner_email", "plan", "status", "starts_at", "expires_at", "revoked_at", "revoke_reason", "paid_total_paise", "paid_count", "needs_review_count"],
        [
            [x["id"], x["salon_code"], x["name"], x["owner_email"], x["plan"], x["status"], x["starts_at"], x["expires_at"], x["revoked_at"], x["revoke_reason"], x["paid_total_paise"], x["paid_count"], x["needs_review_count"]]
            for x in items
        ],
    )


@host_admin.get("/api/host-admin/exports/payments.csv")
def export_payments_csv():
    sess = _require_host_session()
    if not sess:
        return _fail_auth()
    if _is_pg():
        rows = [
            dict(r)
            for r in db.session.execute(
                text("SELECT * FROM lf_host_export_payments(:sess, :now)"),
                {"sess": sess["sid"], "now": utcnow()},
            ).mappings().all()
        ]
    else:
        rows = []
        for p in SubscriptionPayment.query.order_by(SubscriptionPayment.created_at.desc()).all():
            sal = db.session.get(Salon, p.salon_id)
            rows.append(
                {
                    "payment_row_id": p.id,
                    "salon_id": p.salon_id,
                    "salon_name": sal.name if sal else "",
                    "razorpay_order_id": p.razorpay_order_id,
                    "razorpay_payment_id": p.razorpay_payment_id,
                    "razorpay_refund_id": p.razorpay_refund_id,
                    "amount_paise": p.amount_paise,
                    "currency": p.currency,
                    "period_days": p.period_days,
                    "status": p.status,
                    "needs_review": p.needs_review,
                    "error_code": p.error_code,
                    "captured_at": p.captured_at,
                    "refunded_at": p.refunded_at,
                    "created_at": p.created_at,
                }
            )
    _audit("export.payments_csv", metadata={"row_count": len(rows)})
    db.session.commit()
    return _csv_response(
        "payments.csv",
        ["id", "salon_id", "salon_code", "salon_name", "razorpay_order_id", "razorpay_payment_id", "razorpay_refund_id", "amount_paise", "currency", "period_days", "status", "needs_review", "error_code", "captured_at", "refunded_at", "created_at"],
        [
            [
                r["payment_row_id"], r["salon_id"], format_salon_code(r["salon_id"]), r["salon_name"],
                r["razorpay_order_id"], r["razorpay_payment_id"], r["razorpay_refund_id"],
                r["amount_paise"], r["currency"], r["period_days"], r["status"], r["needs_review"],
                r["error_code"], _as_utc(r["captured_at"]).isoformat() if r["captured_at"] else "",
                _as_utc(r["refunded_at"]).isoformat() if r["refunded_at"] else "",
                _as_utc(r["created_at"]).isoformat() if r["created_at"] else "",
            ]
            for r in rows
        ],
    )
