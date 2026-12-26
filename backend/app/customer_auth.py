"""Passwordless email-OTP authentication for customer accounts (strictly isolated from staff/owner cookies)."""
import uuid
from datetime import date, datetime, timedelta, timezone
import jwt
from flask import Blueprint, current_app, g, jsonify, make_response, request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .extensions import db
from .loyalty_service import sync_customer_badges
from .member_qr import generate_member_code, parse_member_qr_input
from .models import (
    ConsentRecord,
    Customer,
    CustomerAuthCode,
    CustomerBadge,
    CustomerProfile,
    CustomerRefreshToken,
    Salon,
    utcnow,
)
from .rate_limit import check_rate_limit, client_ip, rate_limit
from .security import (
    constant_time_equal,
    hash_ip,
    new_otp_code,
    new_referral_code,
    new_token,
    otp_hash,
    token_hash,
)
from .tasks import send_otp_email

customer_auth = Blueprint("customer_auth", __name__, url_prefix="/api/customer/auth")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _fail(message: str, status: int = 400, code: str | None = None):
    payload = {"error": message}
    if code:
        payload["code"] = code
    return jsonify(payload), status


def _mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    keep = local[:1] if len(local) <= 2 else local[:2]
    return f"{keep}***@{domain}"


def _get_active_salon(salon_id) -> Salon | None:
    try:
        salon = db.session.get(Salon, uuid.UUID(str(salon_id)))
    except (ValueError, TypeError):
        return None
    return salon if salon and salon.is_active else None


def _unique_member_code(salon_name: str) -> str:
    code = generate_member_code(salon_name)
    while Customer.query.filter_by(member_code=code).first():
        code = generate_member_code(salon_name)
    return code


def _issue_customer_access_jwt(customer: Customer) -> str:
    now = datetime.now(timezone.utc)
    ttl = current_app.config["JWT_ACCESS_TTL_SECONDS"]
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["CUSTOMER_JWT_AUDIENCE"],
        "sub": str(customer.id),
        "salon_id": str(customer.salon_id),
        "role": "customer",
        "typ": "customer_access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")


def _issue_customer_refresh_jwt(customer: Customer, family_id: uuid.UUID | None = None) -> tuple[str, CustomerRefreshToken]:
    now = utcnow()
    ttl = current_app.config["JWT_REFRESH_TTL_SECONDS"]
    jti = uuid.uuid4().hex
    fam = family_id or uuid.uuid4()
    exp = now + timedelta(seconds=ttl)
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["CUSTOMER_JWT_AUDIENCE"],
        "sub": str(customer.id),
        "salon_id": str(customer.salon_id),
        "role": "customer",
        "typ": "customer_refresh",
        "jti": jti,
        "fam": str(fam),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    raw = jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")
    row = CustomerRefreshToken(
        customer_id=customer.id,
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


def _decode_customer_jwt(raw: str, expected_type: str) -> dict | None:
    try:
        payload = jwt.decode(
            raw,
            current_app.config["JWT_SECRET_KEY"],
            algorithms=["HS256"],
            audience=current_app.config["CUSTOMER_JWT_AUDIENCE"],
            issuer=current_app.config["JWT_ISSUER"],
        )
        if payload.get("typ") != expected_type or payload.get("role") != "customer":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def _set_customer_cookies(response, access_jwt: str, refresh_jwt: str, csrf_token: str) -> None:
    cfg = current_app.config
    common = {
        "secure": cfg["COOKIE_SECURE"],
        "samesite": cfg["COOKIE_SAMESITE"],
        "domain": cfg["COOKIE_DOMAIN"],
    }
    response.set_cookie(
        cfg["CUSTOMER_ACCESS_COOKIE_NAME"],
        access_jwt,
        max_age=cfg["JWT_ACCESS_TTL_SECONDS"],
        httponly=True,
        path="/",
        **common,
    )
    response.set_cookie(
        cfg["CUSTOMER_REFRESH_COOKIE_NAME"],
        refresh_jwt,
        max_age=cfg["JWT_REFRESH_TTL_SECONDS"],
        httponly=True,
        path="/api/customer/auth",
        **common,
    )
    response.set_cookie(
        cfg["CUSTOMER_CSRF_COOKIE_NAME"],
        csrf_token,
        max_age=cfg["JWT_REFRESH_TTL_SECONDS"],
        httponly=False,
        path="/",
        **common,
    )


def _clear_customer_cookies(response) -> None:
    cfg = current_app.config
    response.delete_cookie(cfg["CUSTOMER_ACCESS_COOKIE_NAME"], path="/", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(cfg["CUSTOMER_REFRESH_COOKIE_NAME"], path="/api/customer/auth", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(cfg["CUSTOMER_CSRF_COOKIE_NAME"], path="/", domain=cfg["COOKIE_DOMAIN"])


def _verify_customer_csrf() -> bool:
    if request.method in SAFE_METHODS:
        return True
    csrf_cookie = request.cookies.get(current_app.config["CUSTOMER_CSRF_COOKIE_NAME"], "")
    csrf_header = request.headers.get("X-CSRF-Token", "")
    if not csrf_cookie or not csrf_header:
        return False
    return constant_time_equal(csrf_cookie, csrf_header)


def current_customer(*, enforce_csrf: bool = True) -> Customer | None:
    """Resolve authenticated customer from Bearer header or lfc_access HttpOnly cookie. Strictly rejects staff JWTs."""
    header = request.headers.get("Authorization", "")
    used_cookie = False
    raw = ""
    if header.startswith("Bearer "):
        raw = header[7:].strip()
    else:
        raw = request.cookies.get(current_app.config["CUSTOMER_ACCESS_COOKIE_NAME"], "")
        used_cookie = bool(raw)

    if not raw:
        return None
    if used_cookie and enforce_csrf and not _verify_customer_csrf():
        g.customer_auth_error = "Invalid or missing CSRF token"
        return None

    payload = _decode_customer_jwt(raw, "customer_access")
    if not payload:
        return None
    try:
        cust_uuid = uuid.UUID(payload["sub"])
        salon_uuid = uuid.UUID(payload["salon_id"])
    except (KeyError, ValueError, TypeError):
        return None

    customer = db.session.get(Customer, cust_uuid)
    if not customer or not customer.is_active or customer.salon_id != salon_uuid:
        return None
    salon = db.session.get(Salon, salon_uuid)
    if not salon or not salon.is_active:
        return None
    g.current_customer = customer
    return customer


def _customer_summary(customer: Customer) -> dict:
    profile = db.session.get(CustomerProfile, customer.id)
    salon = db.session.get(Salon, customer.salon_id)
    return {
        "id": str(customer.id),
        "member_code": customer.member_code,
        "name": customer.display_name,
        "email": profile.email if profile else None,
        "email_verified": bool(profile and profile.email_verified_at),
        "phone": profile.phone if profile else None,
        "birthday": profile.birthday.isoformat() if (profile and profile.birthday) else None,
        "stamps": customer.stamps_balance,
        "lifetime_stamps": customer.lifetime_stamps,
        "loyalty_badge": customer.loyalty_badge,
        "salon_id": str(customer.salon_id),
        "salon_name": salon.name if salon else None,
        "salon_timezone": salon.timezone if salon else None,
        "marketing_ok": bool(profile and profile.marketing_ok and profile.opted_out_at is None),
    }


def _customer_session_response(customer: Customer, *, family_id: uuid.UUID | None = None, status: int = 200):
    access_jwt = _issue_customer_access_jwt(customer)
    refresh_jwt, _ = _issue_customer_refresh_jwt(customer, family_id=family_id)
    csrf_token = new_token(18)
    salon = db.session.get(Salon, customer.salon_id)
    db.session.commit()
    body = {
        "access_token": access_jwt,
        "refresh_token": refresh_jwt,
        "csrf_token": csrf_token,
        "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
        "role": "customer",
        "salon_id": str(customer.salon_id),
        "customer": _customer_summary(customer),
        "salon": {
            "id": str(salon.id),
            "name": salon.name,
            "timezone": salon.timezone,
        }
        if salon
        else None,
    }
    resp = make_response(jsonify(body), status)
    _set_customer_cookies(resp, access_jwt, refresh_jwt, csrf_token)
    return resp


def _enforce_otp_request_limits(salon_id, email: str) -> tuple[bool, str | None, int | None]:
    resend_secs = current_app.config["CUSTOMER_OTP_RESEND_SECONDS"]
    redis_client = current_app.extensions["redis"]
    resend_key = f"otp_resend:{salon_id}:{email}"
    if redis_client.get(resend_key):
        return False, f"Please wait {resend_secs} seconds before requesting another code.", 429

    ok, _, _ = check_rate_limit(f"otp_req_email:{salon_id}:{email}", limit=5, window_seconds=900)
    if not ok:
        return False, "Too many verification code requests for this email. Try again in 15 minutes.", 429

    redis_client.set(resend_key, "1", ex=resend_secs)
    return True, None, None


def _create_and_send_otp(
    *,
    salon: Salon,
    email: str,
    purpose: str,
    pending_name: str | None = None,
    pending_phone: str | None = None,
    pending_birthday: date | None = None,
    pending_ref_code: str | None = None,
    pending_marketing_ok: bool = False,
    pending_terms_accepted: bool = False,
    claim_customer_id=None,
) -> tuple[bool, int]:
    now = utcnow()
    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    # Invalidate earlier unconsumed codes for the same salon + email + purpose
    CustomerAuthCode.query.filter(
        CustomerAuthCode.salon_id == salon.id,
        CustomerAuthCode.email == email,
        CustomerAuthCode.purpose == purpose,
        CustomerAuthCode.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)

    code = new_otp_code(6)
    row = CustomerAuthCode(
        salon_id=salon.id,
        email=email,
        purpose=purpose,
        code_hash=otp_hash(code, current_app.config["SECRET_KEY"]),
        pending_name=pending_name,
        pending_phone=pending_phone,
        pending_birthday=pending_birthday,
        pending_ref_code=pending_ref_code,
        pending_marketing_ok=pending_marketing_ok,
        pending_terms_accepted=pending_terms_accepted,
        claim_customer_id=claim_customer_id,
        attempts=0,
        expires_at=now + timedelta(seconds=ttl),
        created_at=now,
    )
    db.session.add(row)
    record_audit(
        f"customer.auth.code_requested",
        salon_id=salon.id,
        actor_type="customer",
        entity_type="customer" if claim_customer_id else None,
        entity_id=claim_customer_id,
        metadata={"purpose": purpose, "email_masked": _mask_email(email)},
    )
    db.session.commit()

    delivered = send_otp_email(
        to=email,
        code=code,
        salon_name=salon.name,
        purpose=purpose,
        ttl_minutes=max(1, ttl // 60),
    )
    return delivered, ttl


@customer_auth.post("/signup/request-code")
@rate_limit(20, 900, prefix="cust_otp_signup_ip")
def signup_request_code():
    data = request.get_json(silent=True) or {}
    salon = _get_active_salon(data.get("salon_id"))
    if not salon:
        return _fail("Valid salon_id is required", 404)

    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    phone = str(data.get("phone") or "").strip()[:32] or None
    ref_code = str(data.get("ref") or "").strip().upper()[:16] or None
    marketing_ok = data.get("marketing_ok") is True
    terms_accepted = data.get("terms_accepted") is True

    if not name or len(name) > 160 or "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return _fail("Enter your name and a valid email address")
    if not terms_accepted:
        return _fail("Please accept the loyalty terms and privacy policy to continue")

    birthday = None
    if data.get("birthday"):
        try:
            birthday = date.fromisoformat(str(data["birthday"]))
        except (ValueError, TypeError):
            return _fail("Birthday must be a valid date (YYYY-MM-DD)")

    if CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first():
        return _fail("This email already has a card at this salon. Use Log in instead.", 409, "email_exists")

    allowed, msg, status = _enforce_otp_request_limits(salon.id, email)
    if not allowed:
        return _fail(msg, status, "rate_limited")

    delivered, ttl = _create_and_send_otp(
        salon=salon,
        email=email,
        purpose="signup",
        pending_name=name,
        pending_phone=phone,
        pending_birthday=birthday,
        pending_ref_code=ref_code,
        pending_marketing_ok=marketing_ok,
        pending_terms_accepted=True,
    )
    if not delivered:
        return _fail("Email delivery is not configured on this server yet.", 503, "email_unconfigured")
    return jsonify(
        {
            "status": "code_sent",
            "purpose": "signup",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/login/request-code")
@rate_limit(20, 900, prefix="cust_otp_login_ip")
def login_request_code():
    data = request.get_json(silent=True) or {}
    salon = _get_active_salon(data.get("salon_id"))
    if not salon:
        return _fail("Valid salon_id is required", 404)
    email = str(data.get("email", "")).strip().lower()
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return _fail("Enter a valid email address")

    allowed, msg, status = _enforce_otp_request_limits(salon.id, email)
    if not allowed:
        return _fail(msg, status, "rate_limited")

    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    profile = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
    if profile:
        customer = db.session.get(Customer, profile.customer_id)
        if customer and customer.is_active:
            delivered, ttl = _create_and_send_otp(
                salon=salon,
                email=email,
                purpose="login",
                claim_customer_id=customer.id,
            )
            if not delivered:
                return _fail("Email delivery is not configured on this server yet.", 503, "email_unconfigured")
    # Return generic success even if email does not exist to prevent account enumeration.
    return jsonify(
        {
            "status": "code_sent",
            "purpose": "login",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/claim/request-code")
@rate_limit(20, 900, prefix="cust_otp_claim_ip")
def claim_request_code():
    """Allow existing card holders (with a /card#<token> URL or member token) to claim their account via emailed OTP."""
    data = request.get_json(silent=True) or {}
    raw_token = str(data.get("token") or "").strip()
    parsed = parse_member_qr_input(raw_token)
    if not parsed.token:
        return _fail("Paste your existing /card#<token> link or opaque member token")

    customer = Customer.query.filter_by(member_token_hash=token_hash(parsed.token), is_active=True).first()
    if not customer:
        return _fail("Card token not found or has been revoked", 404, "card_not_found")
    if parsed.salon_id and parsed.salon_id != str(customer.salon_id):
        return _fail("Card token does not match salon", 403, "salon_mismatch")
    if parsed.member_code and parsed.member_code != customer.member_code:
        return _fail("Card token does not match member code", 403, "member_mismatch")

    salon = db.session.get(Salon, customer.salon_id)
    profile = db.session.get(CustomerProfile, customer.id)
    if not salon or not salon.is_active or not profile or not profile.email:
        return _fail("No email address is registered for this card", 404)

    allowed, msg, status = _enforce_otp_request_limits(salon.id, profile.email)
    if not allowed:
        return _fail(msg, status, "rate_limited")

    delivered, ttl = _create_and_send_otp(
        salon=salon,
        email=profile.email,
        purpose="claim",
        claim_customer_id=customer.id,
    )
    if not delivered:
        return _fail("Email delivery is not configured on this server yet.", 503, "email_unconfigured")
    return jsonify(
        {
            "status": "code_sent",
            "purpose": "claim",
            "salon_id": str(salon.id),
            "salon_name": salon.name,
            "member_code": customer.member_code,
            "email_masked": _mask_email(profile.email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/verify-code")
@rate_limit(30, 900, prefix="cust_otp_verify_ip")
def verify_code():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    purpose = str(data.get("purpose") or "").strip().lower() or None
    if not code.isdigit() or len(code) != 6:
        return _fail("Enter the 6-digit verification code from your email")

    salon = None
    email = str(data.get("email", "")).strip().lower()
    raw_token = str(data.get("token") or "").strip()

    if raw_token and not email:
        parsed = parse_member_qr_input(raw_token)
        if not parsed.token:
            return _fail("Invalid card token")
        cust = Customer.query.filter_by(member_token_hash=token_hash(parsed.token), is_active=True).first()
        prof = db.session.get(CustomerProfile, cust.id) if cust else None
        if not cust or not prof:
            return _fail("Card not found", 404)
        salon = db.session.get(Salon, cust.salon_id)
        email = prof.email
        purpose = purpose or "claim"
    else:
        salon = _get_active_salon(data.get("salon_id"))
        if not salon or "@" not in email:
            return _fail("Valid salon_id and email are required")

    allowed, _, _ = check_rate_limit(f"otp_verify_email:{salon.id}:{email}", limit=10, window_seconds=900)
    if not allowed:
        return _fail("Too many verification attempts. Please wait 15 minutes.", 429, "rate_limited")

    q = CustomerAuthCode.query.filter(
        CustomerAuthCode.salon_id == salon.id,
        CustomerAuthCode.email == email,
        CustomerAuthCode.consumed_at.is_(None),
    )
    if purpose in ("signup", "login", "claim"):
        q = q.filter(CustomerAuthCode.purpose == purpose)
    auth_row = q.order_by(CustomerAuthCode.created_at.desc()).with_for_update().first()

    now = utcnow()
    if not auth_row or auth_row.expires_at <= now:
        db.session.rollback()
        return _fail("Code expired or not found. Please request a new code.", 401, "code_expired")

    max_attempts = current_app.config["CUSTOMER_OTP_MAX_ATTEMPTS"]
    if auth_row.attempts >= max_attempts:
        auth_row.consumed_at = now
        db.session.commit()
        return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")

    expected = otp_hash(code, current_app.config["SECRET_KEY"])
    if not constant_time_equal(auth_row.code_hash, expected):
        auth_row.attempts += 1
        if auth_row.attempts >= max_attempts:
            auth_row.consumed_at = now
            record_audit(
                "customer.auth.code_locked",
                salon_id=salon.id,
                actor_type="customer",
                metadata={"purpose": auth_row.purpose, "email_masked": _mask_email(email)},
            )
            db.session.commit()
            return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")
        db.session.commit()
        remaining = max_attempts - auth_row.attempts
        return _fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401, "invalid_code")

    auth_row.consumed_at = now
    ip_hashed = hash_ip(client_ip(), current_app.config["SECRET_KEY"])
    ua = (request.headers.get("User-Agent") or "")[:255] or None

    if auth_row.purpose == "signup":
        existing_prof = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
        if existing_prof:
            customer = db.session.get(Customer, existing_prof.customer_id)
            existing_prof.email_verified_at = existing_prof.email_verified_at or now
            sync_customer_badges(customer=customer, salon_id=salon.id, now=now)
            return _customer_session_response(customer)

        referrer = None
        if auth_row.pending_ref_code:
            cand = CustomerProfile.query.filter_by(salon_id=salon.id, referral_code=auth_row.pending_ref_code).first()
            if cand and cand.email != email:
                referrer = cand

        member_token = new_token(32)
        member_code = _unique_member_code(salon.name)
        customer = Customer(
            salon_id=salon.id,
            member_code=member_code,
            display_name=auth_row.pending_name or email.split("@")[0],
            member_token_hash=token_hash(member_token),
            stamps_balance=0,
            lifetime_stamps=0,
            loyalty_badge="Bronze",
        )
        db.session.add(customer)
        db.session.flush()

        ref_code = new_referral_code(8)
        while CustomerProfile.query.filter_by(referral_code=ref_code).first():
            ref_code = new_referral_code(8)

        db.session.add(
            CustomerProfile(
                customer_id=customer.id,
                salon_id=salon.id,
                email=email,
                phone=auth_row.pending_phone,
                birthday=auth_row.pending_birthday,
                marketing_ok=bool(auth_row.pending_marketing_ok),
                terms_accepted_at=now,
                email_verified_at=now,
                privacy_version=salon.privacy_policy_version,
                referral_code=ref_code,
                referred_by=referrer.customer_id if referrer else None,
            )
        )
        db.session.add(
            CustomerBadge(
                customer_id=customer.id,
                salon_id=salon.id,
                badge="Bronze",
                unlocked_at=now,
            )
        )
        db.session.add(
            ConsentRecord(
                salon_id=salon.id,
                customer_id=customer.id,
                channel="terms",
                purpose="loyalty_terms",
                action="accepted",
                source="email_otp_signup",
                policy_version=salon.privacy_policy_version,
                ip_hash=ip_hashed,
                user_agent=ua,
                created_at=now,
            )
        )
        db.session.add(
            ConsentRecord(
                salon_id=salon.id,
                customer_id=customer.id,
                channel="email",
                purpose="marketing",
                action="opt_in" if auth_row.pending_marketing_ok else "opt_out",
                source="email_otp_signup",
                policy_version=salon.privacy_policy_version,
                note="Signed up via emailed one-time code",
                ip_hash=ip_hashed,
                user_agent=ua,
                created_at=now,
            )
        )
        record_audit(
            "customer.joined",
            salon_id=salon.id,
            actor_type="customer",
            entity_type="customer",
            entity_id=customer.id,
            metadata={
                "member_code": customer.member_code,
                "loyalty_badge": "Bronze",
                "marketing_ok": bool(auth_row.pending_marketing_ok),
                "referred": bool(referrer),
                "source": "email_otp_signup",
            },
        )
        record_audit(
            "badge.unlocked",
            salon_id=salon.id,
            actor_type="system",
            entity_type="customer",
            entity_id=customer.id,
            metadata={"member_code": customer.member_code, "badge": "Bronze", "lifetime_stamps": 0},
        )
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            return _fail("This email already has an account at this salon.", 409)
        return _customer_session_response(customer, status=201)

    # Login or claim existing card
    customer = db.session.get(Customer, auth_row.claim_customer_id) if auth_row.claim_customer_id else None
    if not customer or not customer.is_active:
        db.session.rollback()
        return _fail("Account not found", 404)
    profile = db.session.get(CustomerProfile, customer.id)
    if profile and not profile.email_verified_at:
        profile.email_verified_at = now
    sync_customer_badges(customer=customer, salon_id=salon.id, now=now)
    record_audit(
        "customer.claimed" if auth_row.purpose == "claim" else "customer.login.succeeded",
        salon_id=salon.id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"member_code": customer.member_code, "stamps_preserved": customer.stamps_balance},
    )
    return _customer_session_response(customer, status=200)


@customer_auth.post("/refresh")
def refresh():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip() or request.cookies.get(
        current_app.config["CUSTOMER_REFRESH_COOKIE_NAME"], ""
    )
    if not raw:
        return _fail("Refresh token required", 401)

    payload = _decode_customer_jwt(raw, "customer_refresh")
    if not payload or "jti" not in payload:
        resp = make_response(_fail("Invalid or expired refresh token", 401))
        _clear_customer_cookies(resp)
        return resp

    now = utcnow()
    row = db.session.execute(
        select(CustomerRefreshToken).where(CustomerRefreshToken.jti == payload["jti"]).with_for_update()
    ).scalar_one_or_none()
    if not row or not constant_time_equal(row.token_hash, token_hash(raw)):
        resp = make_response(_fail("Refresh token not recognized", 401))
        _clear_customer_cookies(resp)
        return resp

    customer = db.session.get(Customer, row.customer_id)
    if row.revoked_at is not None or row.expires_at <= now or not customer or not customer.is_active:
        if row.replaced_by_jti is not None:
            CustomerRefreshToken.query.filter(
                CustomerRefreshToken.family_id == row.family_id,
                CustomerRefreshToken.revoked_at.is_(None),
            ).update({"revoked_at": now}, synchronize_session=False)
            record_audit(
                "customer.auth.refresh_reused",
                salon_id=customer.salon_id if customer else None,
                actor_type="customer",
                entity_type="customer_refresh_token",
                entity_id=row.id,
                metadata={"family_id": str(row.family_id)},
            )
            db.session.commit()
        resp = make_response(_fail("Session expired. Please sign in again.", 401))
        _clear_customer_cookies(resp)
        return resp

    new_access = _issue_customer_access_jwt(customer)
    new_refresh, new_row = _issue_customer_refresh_jwt(customer, family_id=row.family_id)
    csrf_token = new_token(18)
    row.revoked_at = now
    row.replaced_by_jti = new_row.jti
    db.session.commit()

    salon = db.session.get(Salon, customer.salon_id)
    resp = make_response(
        jsonify(
            {
                "access_token": new_access,
                "refresh_token": new_refresh,
                "csrf_token": csrf_token,
                "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
                "role": "customer",
                "salon_id": str(customer.salon_id),
                "customer": _customer_summary(customer),
                "salon": {"id": str(salon.id), "name": salon.name, "timezone": salon.timezone} if salon else None,
            }
        )
    )
    _set_customer_cookies(resp, new_access, new_refresh, csrf_token)
    return resp


@customer_auth.post("/logout")
def logout():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip() or request.cookies.get(
        current_app.config["CUSTOMER_REFRESH_COOKIE_NAME"], ""
    )
    customer = current_customer(enforce_csrf=False)
    now = utcnow()
    if raw:
        payload = _decode_customer_jwt(raw, "customer_refresh")
        if payload and "jti" in payload:
            row = CustomerRefreshToken.query.filter_by(jti=payload["jti"]).first()
            if row:
                CustomerRefreshToken.query.filter(
                    CustomerRefreshToken.family_id == row.family_id,
                    CustomerRefreshToken.revoked_at.is_(None),
                ).update({"revoked_at": now}, synchronize_session=False)
                if not customer:
                    customer = db.session.get(Customer, row.customer_id)
    if customer:
        record_audit(
            "customer.logout",
            salon_id=customer.salon_id,
            actor_type="customer",
            entity_type="customer",
            entity_id=customer.id,
        )
        db.session.commit()
    resp = make_response(jsonify({"status": "logged_out"}))
    _clear_customer_cookies(resp)
    return resp


@customer_auth.get("/me")
def me():
    customer = current_customer(enforce_csrf=False)
    if not customer:
        return _fail("Authentication required", 401, "unauthorized")
    csrf_token = request.cookies.get(current_app.config["CUSTOMER_CSRF_COOKIE_NAME"]) or new_token(18)
    salon = db.session.get(Salon, customer.salon_id)
    resp = make_response(
        jsonify(
            {
                "customer": _customer_summary(customer),
                "salon": {"id": str(salon.id), "name": salon.name, "timezone": salon.timezone} if salon else None,
                "csrf_token": csrf_token,
            }
        )
    )
    if not request.cookies.get(current_app.config["CUSTOMER_CSRF_COOKIE_NAME"]):
        resp.set_cookie(
            current_app.config["CUSTOMER_CSRF_COOKIE_NAME"],
            csrf_token,
            max_age=current_app.config["JWT_REFRESH_TTL_SECONDS"],
            httponly=False,
            secure=current_app.config["COOKIE_SECURE"],
            samesite=current_app.config["COOKIE_SAMESITE"],
            domain=current_app.config["COOKIE_DOMAIN"],
            path="/",
        )
    return resp
