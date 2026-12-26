"""Pool-safe PostgreSQL RLS tenant context and narrow SECURITY DEFINER lookup helpers.

No app.mode setting exists or can bypass row-level security.
Tenant context is stored in ContextVars and applied transaction-locally via
`set_config('app.salon_id', ..., true)` (`SET LOCAL`) inside SQLAlchemy's
`after_begin` event so it:
  1. Survives commits/rollbacks (automatically re-applied on the next transaction),
  2. Discards automatically at transaction end in PostgreSQL, and
  3. Never leaks across pooled connections or requests.
"""
from __future__ import annotations

import contextvars
import uuid
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from .extensions import db
from .models import (
    AuditLog,
    Customer,
    CustomerRefreshToken,
    IdempotencyKey,
    LoyaltyProgram,
    RefreshToken,
    Salon,
    Staff,
    StaffCredential,
)

_current_salon_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("lf_rls_salon_id", default=None)
_current_account_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("lf_rls_account_id", default=None)
_events_registered = False


def _norm_uuid_str(val) -> str | None:
    if val in (None, ""):
        return None
    return str(uuid.UUID(str(val)))


def get_tenant_context() -> str | None:
    return _current_salon_id.get()


def get_account_context() -> str | None:
    return _current_account_id.get()


def _apply_guc(connection, name: str, value: str | None) -> None:
    if connection.dialect.name != "postgresql":
        return
    connection.execute(text(f"SELECT set_config('{name}', :val, true)"), {"val": value or ""})


def register_rls_hooks(app) -> None:
    """Register SQLAlchemy transaction hooks and Flask request boundary resets."""
    global _events_registered
    if not _events_registered:
        @event.listens_for(Session, "after_begin")
        def _on_after_begin(session, transaction, connection):
            if connection.dialect.name != "postgresql":
                return
            _apply_guc(connection, "app.salon_id", _current_salon_id.get())
            _apply_guc(connection, "app.account_id", _current_account_id.get())

        _events_registered = True

    @app.before_request
    def _clear_rls_before_request():
        _current_salon_id.set(None)
        _current_account_id.set(None)

    @app.teardown_request
    def _clear_rls_teardown_request(_exc):
        _current_salon_id.set(None)
        _current_account_id.set(None)


def _in_tx() -> bool:
    return db.session().in_transaction()


def set_tenant_context(salon_id) -> str | None:
    """Set the transaction-local tenant salon_id for the current request/job."""
    sid = _norm_uuid_str(salon_id)
    _current_salon_id.set(sid)
    if db.engine.dialect.name == "postgresql" and _in_tx():
        db.session.execute(text("SELECT set_config('app.salon_id', :val, true)"), {"val": sid or ""})
    return sid


def set_account_context(account_id) -> str | None:
    """Set the transaction-local customer account_id (used by My Salons)."""
    aid = _norm_uuid_str(account_id)
    _current_account_id.set(aid)
    if db.engine.dialect.name == "postgresql" and _in_tx():
        db.session.execute(text("SELECT set_config('app.account_id', :val, true)"), {"val": aid or ""})
    return aid


def clear_rls_context() -> None:
    _current_salon_id.set(None)
    _current_account_id.set(None)
    if db.engine.dialect.name == "postgresql" and _in_tx():
        db.session.execute(text("SELECT set_config('app.salon_id', '', true), set_config('app.account_id', '', true)"))


@contextmanager
def tenant_context(salon_id):
    """Scoped tenant context manager for Celery jobs, CLI scripts, and tests."""
    sid = _norm_uuid_str(salon_id)
    tok = _current_salon_id.set(sid)
    try:
        if db.engine.dialect.name == "postgresql" and _in_tx():
            db.session.execute(text("SELECT set_config('app.salon_id', :val, true)"), {"val": sid or ""})
        yield sid
    finally:
        _current_salon_id.reset(tok)
        if db.engine.dialect.name == "postgresql" and _in_tx():
            prev = _current_salon_id.get()
            db.session.execute(text("SELECT set_config('app.salon_id', :val, true)"), {"val": prev or ""})


@contextmanager
def account_context(account_id):
    aid = _norm_uuid_str(account_id)
    tok = _current_account_id.set(aid)
    try:
        if db.engine.dialect.name == "postgresql" and _in_tx():
            db.session.execute(text("SELECT set_config('app.account_id', :val, true)"), {"val": aid or ""})
        yield aid
    finally:
        _current_account_id.reset(tok)
        if db.engine.dialect.name == "postgresql" and _in_tx():
            prev = _current_account_id.get()
            db.session.execute(text("SELECT set_config('app.account_id', :val, true)"), {"val": prev or ""})


def verify_rls_db_role(engine=None) -> dict:
    """Refuse to start if the PostgreSQL database role is superuser or has BYPASSRLS."""
    eng = engine or db.engine
    if eng.dialect.name != "postgresql":
        return {"dialect": eng.dialect.name, "checked": False}
    with eng.connect() as conn:
        row = conn.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        ).one()
    role_name, is_super, has_bypass = row[0], bool(row[1]), bool(row[2])
    if is_super or has_bypass:
        raise RuntimeError(
            f"Refusing to start: PostgreSQL role '{role_name}' must NOT be superuser or have BYPASSRLS "
            f"(rolsuper={is_super}, rolbypassrls={has_bypass}). Use a dedicated NOBYPASSRLS role (e.g. loyalty_app)."
        )
    return {"dialect": "postgresql", "checked": True, "role": role_name, "rolsuper": is_super, "rolbypassrls": has_bypass}


def _is_pg() -> bool:
    return db.engine.dialect.name == "postgresql"


# ---------- Narrow SECURITY DEFINER Helpers (with SQLite fallback for fast unit tests) ----------

def salon_exists_active(salon_id) -> bool:
    try:
        sid = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return False
    if _is_pg():
        return bool(db.session.execute(text("SELECT lf_salon_exists(:sid)"), {"sid": sid}).scalar())
    salon = db.session.get(Salon, sid)
    return bool(salon and salon.is_active)


def list_active_salon_ids() -> list[uuid.UUID]:
    if _is_pg():
        rows = db.session.execute(text("SELECT salon_id FROM lf_list_active_salon_ids()")).all()
        return [r[0] if isinstance(r[0], uuid.UUID) else uuid.UUID(str(r[0])) for r in rows]
    return [row[0] for row in db.session.query(Salon.id).filter_by(is_active=True).all()]


def lookup_staff_login(email: str) -> dict | None:
    norm = (email or "").strip().lower()
    if not norm:
        return None
    if _is_pg():
        row = db.session.execute(
            text(
                "SELECT staff_id, salon_id, role, is_active, password_hash "
                "FROM lf_lookup_staff_login(:email)"
            ),
            {"email": norm},
        ).mappings().first()
        return dict(row) if row else None
    cred = StaffCredential.query.filter_by(email=norm).first()
    if not cred:
        return None
    staff = db.session.get(Staff, cred.staff_id)
    if not staff:
        return None
    return {
        "staff_id": staff.id,
        "salon_id": staff.salon_id,
        "role": staff.role,
        "is_active": staff.is_active,
        "password_hash": cred.password_hash,
    }


def lookup_staff_by_id(staff_id) -> dict | None:
    try:
        sid = uuid.UUID(str(staff_id))
    except (ValueError, TypeError):
        return None
    if _is_pg():
        row = db.session.execute(
            text(
                "SELECT id, salon_id, email, full_name, role, is_active "
                "FROM lf_lookup_staff_by_id(:sid)"
            ),
            {"sid": sid},
        ).mappings().first()
        return dict(row) if row else None
    staff = db.session.get(Staff, sid)
    if not staff:
        return None
    return {
        "id": staff.id,
        "salon_id": staff.salon_id,
        "email": staff.email,
        "full_name": staff.full_name,
        "role": staff.role,
        "is_active": staff.is_active,
    }


def insert_staff_refresh_token(
    *,
    staff_id: uuid.UUID,
    salon_id: uuid.UUID | None,
    jti: str,
    family_id: uuid.UUID,
    token_hash_val: str,
    expires_at: datetime,
    user_agent: str | None,
    ip_hash: str | None,
    created_at: datetime,
) -> uuid.UUID:
    if _is_pg():
        tid = db.session.execute(
            text(
                "SELECT lf_insert_refresh_token("
                ":staff_id, :salon_id, :jti, :family_id, :token_hash, :expires_at, :ua, :ip_hash, :created_at)"
            ),
            {
                "staff_id": staff_id,
                "salon_id": salon_id,
                "jti": jti,
                "family_id": family_id,
                "token_hash": token_hash_val,
                "expires_at": expires_at,
                "ua": user_agent,
                "ip_hash": ip_hash,
                "created_at": created_at,
            },
        ).scalar_one()
        return tid if isinstance(tid, uuid.UUID) else uuid.UUID(str(tid))
    row = RefreshToken(
        staff_id=staff_id,
        salon_id=salon_id,
        jti=jti,
        family_id=family_id,
        token_hash=token_hash_val,
        expires_at=expires_at,
        user_agent=user_agent,
        ip_hash=ip_hash,
        created_at=created_at,
    )
    db.session.add(row)
    db.session.flush()
    return row.id


def lookup_staff_refresh(jti: str) -> dict | None:
    if _is_pg():
        row = db.session.execute(
            text(
                "SELECT id, staff_id, salon_id, family_id, token_hash, expires_at, revoked_at, replaced_by_jti "
                "FROM lf_lookup_staff_refresh(:jti)"
            ),
            {"jti": jti},
        ).mappings().first()
        return dict(row) if row else None
    row = RefreshToken.query.filter_by(jti=jti).with_for_update().first()
    if not row:
        return None
    return {
        "id": row.id,
        "staff_id": row.staff_id,
        "salon_id": row.salon_id,
        "family_id": row.family_id,
        "token_hash": row.token_hash,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "replaced_by_jti": row.replaced_by_jti,
    }


def rotate_or_revoke_staff_refresh(
    *,
    token_id: uuid.UUID,
    family_id: uuid.UUID,
    now: datetime,
    replaced_by_jti: str | None = None,
    revoke_family: bool = False,
) -> None:
    if _is_pg():
        db.session.execute(
            text("SELECT lf_rotate_or_revoke_staff_refresh(:tid, :fam, :now, :replaced, :revoke_fam)"),
            {
                "tid": token_id,
                "fam": family_id,
                "now": now,
                "replaced": replaced_by_jti,
                "revoke_fam": bool(revoke_family),
            },
        )
        return
    if revoke_family:
        RefreshToken.query.filter(
            RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None)
        ).update({"revoked_at": now}, synchronize_session=False)
    else:
        row = db.session.get(RefreshToken, token_id)
        if row:
            row.revoked_at = now
            row.replaced_by_jti = replaced_by_jti


def update_staff_password(*, staff_id: uuid.UUID, password_hash_val: str, now: datetime) -> None:
    if _is_pg():
        db.session.execute(
            text("SELECT lf_update_staff_password(:sid, :pw_hash, :now)"),
            {"sid": staff_id, "pw_hash": password_hash_val, "now": now},
        )
        return
    cred = db.session.get(StaffCredential, staff_id)
    if cred:
        cred.password_hash = password_hash_val
        cred.password_changed_at = now
    RefreshToken.query.filter(
        RefreshToken.staff_id == staff_id, RefreshToken.revoked_at.is_(None)
    ).update({"revoked_at": now}, synchronize_session=False)


def insert_system_audit(
    *,
    actor_staff_id: uuid.UUID | None,
    actor_type: str,
    event_type: str,
    entity_type: str | None,
    entity_id: uuid.UUID | None,
    request_id: str | None,
    metadata: dict,
) -> None:
    import json

    if _is_pg():
        db.session.execute(
            text(
                "SELECT lf_insert_system_audit("
                ":actor_staff_id, :actor_type, :event_type, :entity_type, :entity_id, :request_id, CAST(:meta AS jsonb))"
            ),
            {
                "actor_staff_id": actor_staff_id,
                "actor_type": actor_type,
                "event_type": event_type,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "request_id": request_id,
                "meta": json.dumps(metadata or {}),
            },
        )
        return
    db.session.add(
        AuditLog(
            salon_id=None,
            actor_staff_id=actor_staff_id,
            actor_type=actor_type,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=request_id,
            metadata_json=metadata or {},
        )
    )


def create_salon_row(*, name: str, timezone: str, cooldown_hours: int = 20) -> uuid.UUID:
    if _is_pg():
        sid = db.session.execute(
            text("SELECT lf_create_salon(:name, :tz, :cooldown)"),
            {"name": name, "tz": timezone, "cooldown": int(cooldown_hours)},
        ).scalar_one()
        return sid if isinstance(sid, uuid.UUID) else uuid.UUID(str(sid))
    salon = Salon(name=name, timezone=timezone, cooldown_hours=cooldown_hours)
    db.session.add(salon)
    db.session.flush()
    return salon.id


def admin_list_salons_rows(admin_staff_id: uuid.UUID, *, active_only: bool = False) -> list[dict]:
    if _is_pg():
        rows = db.session.execute(
            text(
                "SELECT id, name, timezone, is_active, cooldown_hours, members, staff_count, created_at "
                "FROM lf_admin_list_salons(:admin_id, :active_only)"
            ),
            {"admin_id": admin_staff_id, "active_only": bool(active_only)},
        ).mappings().all()
        return [dict(r) for r in rows]
    q = Salon.query
    if active_only:
        q = q.filter_by(is_active=True).order_by(Salon.name.asc())
    else:
        q = q.order_by(Salon.created_at.desc())
    out = []
    for s in q.all():
        out.append(
            {
                "id": s.id,
                "name": s.name,
                "timezone": s.timezone,
                "is_active": s.is_active,
                "cooldown_hours": s.cooldown_hours,
                "members": Customer.query.filter_by(salon_id=s.id).count(),
                "staff_count": Staff.query.filter_by(salon_id=s.id, is_active=True).count(),
                "created_at": s.created_at,
            }
        )
    return out


def lookup_customer_by_token_hash(tok_hash: str) -> dict | None:
    if _is_pg():
        row = db.session.execute(
            text(
                "SELECT customer_id, salon_id, member_code, is_active "
                "FROM lf_lookup_customer_by_token_hash(:tok_hash)"
            ),
            {"tok_hash": tok_hash},
        ).mappings().first()
        return dict(row) if row else None
    cust = Customer.query.filter_by(member_token_hash=tok_hash, is_active=True).first()
    if not cust:
        return None
    return {
        "customer_id": cust.id,
        "salon_id": cust.salon_id,
        "member_code": cust.member_code,
        "is_active": cust.is_active,
    }


def lookup_customer_refresh(jti: str) -> dict | None:
    if _is_pg():
        row = db.session.execute(
            text(
                "SELECT id, customer_id, account_id, salon_id, family_id, token_hash, expires_at, revoked_at, replaced_by_jti "
                "FROM lf_lookup_customer_refresh(:jti)"
            ),
            {"jti": jti},
        ).mappings().first()
        return dict(row) if row else None
    row = CustomerRefreshToken.query.filter_by(jti=jti).with_for_update().first()
    if not row:
        return None
    return {
        "id": row.id,
        "customer_id": row.customer_id,
        "account_id": row.account_id,
        "salon_id": row.salon_id,
        "family_id": row.family_id,
        "token_hash": row.token_hash,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "replaced_by_jti": row.replaced_by_jti,
    }


def member_code_exists(code: str) -> bool:
    if _is_pg():
        return bool(db.session.execute(text("SELECT lf_member_code_exists(:code)"), {"code": code}).scalar())
    return bool(Customer.query.filter_by(member_code=code).first())


def referral_code_exists(code: str) -> bool:
    if _is_pg():
        return bool(db.session.execute(text("SELECT lf_referral_code_exists(:code)"), {"code": code}).scalar())
    from .models import CustomerProfile

    return bool(CustomerProfile.query.filter_by(referral_code=code).first())


def find_salons_for_opt_out(*, email: str = "", phone: str = "") -> list[uuid.UUID]:
    if _is_pg():
        rows = db.session.execute(
            text("SELECT salon_id FROM lf_find_salons_for_opt_out(:email, :phone)"),
            {"email": (email or "").strip().lower(), "phone": (phone or "").strip()},
        ).all()
        return [r[0] if isinstance(r[0], uuid.UUID) else uuid.UUID(str(r[0])) for r in rows]
    from .models import CustomerProfile

    q = CustomerProfile.query
    if email:
        q = q.filter(CustomerProfile.email == email.strip().lower())
    elif phone:
        q = q.filter(CustomerProfile.phone == phone.strip())
    else:
        return []
    return list({p.salon_id for p in q.all()})


def lookup_salon_by_kiosk_hash(tok_hash: str) -> dict | None:
    if not tok_hash:
        return None
    if _is_pg():
        row = db.session.execute(
            text("SELECT id, is_active FROM lf_lookup_salon_by_kiosk_hash(:h)"),
            {"h": tok_hash},
        ).mappings().first()
        return dict(row) if row else None
    salon = Salon.query.filter_by(kiosk_token_hash=tok_hash).first()
    if not salon:
        return None
    return {"id": salon.id, "is_active": salon.is_active}


def find_salons_by_customer_email(email: str) -> list[dict]:
    norm = (email or "").strip().lower()
    if not norm:
        return []
    if _is_pg():
        rows = db.session.execute(
            text("SELECT salon_id, customer_id, is_active FROM lf_find_salons_by_customer_email(:email)"),
            {"email": norm},
        ).mappings().all()
        return [dict(r) for r in rows]
    from .models import CustomerProfile

    rows = (
        db.session.query(CustomerProfile.salon_id, CustomerProfile.customer_id, Customer.is_active)
        .join(Customer, Customer.id == CustomerProfile.customer_id)
        .filter(CustomerProfile.email == norm)
        .all()
    )
    return [{"salon_id": r[0], "customer_id": r[1], "is_active": r[2]} for r in rows]


def customer_belongs_to_account(account_id: uuid.UUID, salon_id: uuid.UUID) -> uuid.UUID | None:
    if _is_pg():
        row = db.session.execute(
            text("SELECT customer_id, is_active FROM lf_customer_belongs_to_account(:aid, :sid)"),
            {"aid": account_id, "sid": salon_id},
        ).first()
        if not row or not row[1]:
            return None
        return row[0] if isinstance(row[0], uuid.UUID) else uuid.UUID(str(row[0]))
    cust = (
        Customer.query.join(Salon, Salon.id == Customer.salon_id)
        .filter(
            Customer.account_id == account_id,
            Customer.salon_id == salon_id,
            Customer.is_active.is_(True),
            Salon.is_active.is_(True),
        )
        .first()
    )
    return cust.id if cust else None


def my_salons_rows(account_id: uuid.UUID) -> list[dict]:
    with account_context(account_id):
        if _is_pg():
            rows = db.session.execute(
                text(
                    "SELECT salon_id, salon_name, salon_timezone, customer_id, member_code, "
                    "stamps_balance, lifetime_stamps, loyalty_badge FROM lf_my_salons()"
                )
            ).mappings().all()
            return [dict(r) for r in rows]
        rows = (
            db.session.query(Salon, Customer)
            .join(Customer, Customer.salon_id == Salon.id)
            .filter(Customer.account_id == account_id, Customer.is_active.is_(True), Salon.is_active.is_(True))
            .order_by(Customer.updated_at.desc())
            .all()
        )
        return [
            {
                "salon_id": s.id,
                "salon_name": s.name,
                "salon_timezone": s.timezone,
                "customer_id": c.id,
                "member_code": c.member_code,
                "stamps_balance": c.stamps_balance,
                "lifetime_stamps": c.lifetime_stamps,
                "loyalty_badge": c.loyalty_badge,
            }
            for s, c in rows
        ]


def create_email_login_code(*, email: str, code_hash_val: str, expires_at: datetime, now: datetime) -> uuid.UUID:
    norm = email.strip().lower()
    if _is_pg():
        cid = db.session.execute(
            text("SELECT lf_create_email_login_code(:email, :ch, :exp, :now)"),
            {"email": norm, "ch": code_hash_val, "exp": expires_at, "now": now},
        ).scalar_one()
        return cid if isinstance(cid, uuid.UUID) else uuid.UUID(str(cid))
    from .models import CustomerAuthCode

    CustomerAuthCode.query.filter(
        CustomerAuthCode.salon_id.is_(None),
        CustomerAuthCode.email == norm,
        CustomerAuthCode.purpose == "login",
        CustomerAuthCode.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)
    row = CustomerAuthCode(
        salon_id=None,
        email=norm,
        purpose="login",
        code_hash=code_hash_val,
        attempts=0,
        expires_at=expires_at,
        created_at=now,
    )
    db.session.add(row)
    db.session.flush()
    return row.id


def lookup_email_login_code(email: str) -> dict | None:
    norm = email.strip().lower()
    if _is_pg():
        row = db.session.execute(
            text("SELECT id, code_hash, attempts, expires_at FROM lf_lookup_email_login_code(:email)"),
            {"email": norm},
        ).mappings().first()
        return dict(row) if row else None
    from .models import CustomerAuthCode

    row = (
        CustomerAuthCode.query.filter(
            CustomerAuthCode.salon_id.is_(None),
            CustomerAuthCode.email == norm,
            CustomerAuthCode.purpose == "login",
            CustomerAuthCode.consumed_at.is_(None),
        )
        .order_by(CustomerAuthCode.created_at.desc())
        .with_for_update()
        .first()
    )
    if not row:
        return None
    return {"id": row.id, "code_hash": row.code_hash, "attempts": row.attempts, "expires_at": row.expires_at}


def update_email_login_code(*, code_id: uuid.UUID, attempts: int, consumed_at: datetime | None) -> None:
    if _is_pg():
        db.session.execute(
            text("SELECT lf_update_email_login_code(:id, :att, :cons)"),
            {"id": code_id, "att": int(attempts), "cons": consumed_at},
        )
        return
    from .models import CustomerAuthCode

    row = db.session.get(CustomerAuthCode, code_id)
    if row:
        row.attempts = attempts
        row.consumed_at = consumed_at


def insert_customer_refresh_token(
    *,
    customer_id: uuid.UUID | None,
    account_id: uuid.UUID | None,
    salon_id: uuid.UUID | None,
    jti: str,
    family_id: uuid.UUID,
    token_hash_val: str,
    expires_at: datetime,
    user_agent: str | None,
    ip_hash: str | None,
    created_at: datetime,
) -> uuid.UUID:
    if _is_pg():
        tid = db.session.execute(
            text(
                "SELECT lf_insert_customer_refresh("
                ":cid, :aid, :sid, :jti, :fam, :th, :exp, :ua, :ip, :ca)"
            ),
            {
                "cid": customer_id,
                "aid": account_id,
                "sid": salon_id,
                "jti": jti,
                "fam": family_id,
                "th": token_hash_val,
                "exp": expires_at,
                "ua": user_agent,
                "ip": ip_hash,
                "ca": created_at,
            },
        ).scalar_one()
        return tid if isinstance(tid, uuid.UUID) else uuid.UUID(str(tid))
    row = CustomerRefreshToken(
        customer_id=customer_id,
        account_id=account_id,
        salon_id=salon_id,
        jti=jti,
        family_id=family_id,
        token_hash=token_hash_val,
        expires_at=expires_at,
        user_agent=user_agent,
        ip_hash=ip_hash,
        created_at=created_at,
    )
    db.session.add(row)
    db.session.flush()
    return row.id


def revoke_customer_refresh_family(family_id: uuid.UUID, now: datetime) -> None:
    if _is_pg():
        db.session.execute(
            text("SELECT lf_revoke_customer_refresh_family(:fam, :now)"),
            {"fam": family_id, "now": now},
        )
        return
    CustomerRefreshToken.query.filter(
        CustomerRefreshToken.family_id == family_id,
        CustomerRefreshToken.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)


def cleanup_null_idempotency_keys(now: datetime) -> int:
    if _is_pg():
        return int(db.session.execute(text("SELECT lf_cleanup_null_idempotency_keys(:now)"), {"now": now}).scalar() or 0)
    return int(
        IdempotencyKey.query.filter(IdempotencyKey.salon_id.is_(None), IdempotencyKey.expires_at <= now).delete(
            synchronize_session=False
        )
        or 0
    )
