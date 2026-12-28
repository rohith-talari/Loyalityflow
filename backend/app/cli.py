"""CLI commands: idempotent seed, password rotation, QR rotation, and schema initialization."""
import os
import click
from flask import Blueprint, current_app
from .audit import record_audit
from .db_rls import list_active_salon_ids, tenant_context
from .extensions import db
from .models import LoyaltyProgram, RefreshToken, Salon, Staff, StaffCredential, utcnow
from .qr_service import ensure_daily_qr
from .security import hash_password

cli_bp = Blueprint("cli", __name__, cli_group=None)


def _upsert_account(*, email: str, password: str, role: str, full_name: str, salon_id=None) -> tuple[Staff, bool]:
    norm = email.strip().lower()
    staff = Staff.query.filter_by(email=norm).first()
    created = False
    if not staff:
        staff = Staff(email=norm, full_name=full_name, role=role, salon_id=salon_id, is_active=True)
        db.session.add(staff)
        db.session.flush()
        created = True
    cred = db.session.get(StaffCredential, staff.id)
    if not cred:
        db.session.add(
            StaffCredential(staff_id=staff.id, salon_id=salon_id, email=norm, password_hash=hash_password(password))
        )
    return staff, created


@cli_bp.cli.command("seed")
def seed():
    """Idempotently seed a default salon, loyalty program, owner, staff, and optional platform admin."""
    is_prod = current_app.config.get("ENV") == "production"

    salon_name = os.environ.get("SEED_SALON_NAME", "LoyaltyFlow Salon").strip()
    salon_tz = os.environ.get("SEED_SALON_TIMEZONE", "Asia/Kolkata").strip()
    owner_email = os.environ.get("SEED_OWNER_EMAIL", "owner@loyaltyflow.local").strip().lower()
    staff_email = os.environ.get("SEED_STAFF_EMAIL", "staff@loyaltyflow.local").strip().lower()
    admin_email = os.environ.get("SEED_ADMIN_EMAIL", "admin@loyaltyflow.local").strip().lower()

    owner_password = os.environ.get("SEED_OWNER_PASSWORD") or (None if is_prod else "OwnerPass123!")
    staff_password = os.environ.get("SEED_STAFF_PASSWORD") or (None if is_prod else "StaffPass123!")
    admin_password = os.environ.get("SEED_ADMIN_PASSWORD") or (None if is_prod else "AdminPass123!")

    if is_prod and (not owner_password or not admin_password):
        raise click.ClickException("Set SEED_OWNER_PASSWORD and SEED_ADMIN_PASSWORD in production")

    salon = Salon.query.filter_by(name=salon_name).first()
    if not salon:
        seed_lat = float(os.environ["SEED_SALON_LAT"]) if os.environ.get("SEED_SALON_LAT") else None
        seed_lng = float(os.environ["SEED_SALON_LNG"]) if os.environ.get("SEED_SALON_LNG") else None
        seed_radius = int(os.environ.get("SEED_GEOFENCE_RADIUS_METERS", "100"))
        salon = Salon(
            name=salon_name,
            timezone=salon_tz,
            cooldown_hours=current_app.config["VISIT_COOLDOWN_HOURS"],
            latitude=seed_lat,
            longitude=seed_lng,
            geofence_radius_meters=seed_radius,
            winback_days=current_app.config["WINBACK_DAYS"],
        )
        db.session.add(salon)
        db.session.flush()
        record_audit(
            "admin.salon.created",
            salon_id=salon.id,
            actor_type="system",
            entity_type="salon",
            entity_id=salon.id,
            metadata={"name": salon.name, "timezone": salon.timezone, "source": "seed"},
        )

    program = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
    if not program:
        program = LoyaltyProgram(
            salon_id=salon.id,
            stamps_required=current_app.config["DEFAULT_STAMPS_REQUIRED"],
            reward_name="Free signature service",
            reward_validity_days=current_app.config["DEFAULT_REWARD_VALIDITY_DAYS"],
            referral_bonus_stamps=current_app.config["DEFAULT_REFERRAL_BONUS_STAMPS"],
        )
        db.session.add(program)

    owner, owner_created = _upsert_account(
        email=owner_email,
        password=owner_password,
        role="owner",
        full_name="Salon Owner",
        salon_id=salon.id,
    )
    staff_member = None
    staff_created = False
    if staff_password:
        staff_member, staff_created = _upsert_account(
            email=staff_email,
            password=staff_password,
            role="staff",
            full_name="Front Desk Staff",
            salon_id=salon.id,
        )
    admin = None
    admin_created = False
    if admin_password:
        admin, admin_created = _upsert_account(
            email=admin_email,
            password=admin_password,
            role="platform_admin",
            full_name="Platform Admin",
            salon_id=None,
        )

    db.session.commit()

    # Warm daily QR if Redis is reachable (never fail seed if Redis isn't started yet).
    try:
        ensure_daily_qr(salon)
    except Exception as exc:
        click.echo(f"Note: daily QR warm-up skipped ({exc})", err=True)

    click.echo(f"SALON_ID={salon.id}")
    click.echo(f"SALON_NAME={salon.name}")
    click.echo(f"SALON_TIMEZONE={salon.timezone}")
    click.echo(f"OWNER_EMAIL={owner.email} (created={owner_created})")
    if staff_member:
        click.echo(f"STAFF_EMAIL={staff_member.email} (created={staff_created})")
    if admin:
        click.echo(f"ADMIN_EMAIL={admin.email} (created={admin_created})")


@cli_bp.cli.command("set-password")
@click.argument("email")
@click.password_option()
def set_password(email: str, password: str):
    """Set/rotate password for an existing staff or admin account and revoke all active sessions."""
    norm = email.strip().lower()
    if len(password) < 10:
        raise click.ClickException("Password must be at least 10 characters")
    staff = Staff.query.filter_by(email=norm).first()
    if not staff:
        raise click.ClickException(f"Unknown email: {norm}")
    now = utcnow()
    cred = db.session.get(StaffCredential, staff.id)
    new_hash = hash_password(password)
    if cred:
        cred.password_hash = new_hash
        cred.password_changed_at = now
    else:
        db.session.add(StaffCredential(staff_id=staff.id, email=norm, password_hash=new_hash, password_changed_at=now))
    RefreshToken.query.filter(RefreshToken.staff_id == staff.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": now}, synchronize_session=False
    )
    record_audit(
        "auth.password.changed",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="system",
        entity_type="staff",
        entity_id=staff.id,
        metadata={"source": "cli"},
    )
    db.session.commit()
    click.echo(f"Password updated and active sessions revoked for {norm}")


@cli_bp.cli.command("rotate-qrs")
def rotate_qrs():
    """Ensure every active salon has an active daily QR for its current local date."""
    count = 0
    for sid in list_active_salon_ids():
        with tenant_context(sid):
            salon = db.session.get(Salon, sid)
            if not salon:
                continue
            row, _ = ensure_daily_qr(salon)
            click.echo(f"{salon.id} ({salon.timezone}) -> {row.local_date} [{row.status}]")
            count += 1
    click.echo(f"Ensured daily QR for {count} salon(s).")


@cli_bp.cli.command("create-host-admin")
@click.option("--email", prompt=True, help="Single host administrator login email.")
@click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True, help="Strong password (12+ characters).")
def create_host_admin(email: str, password: str):
    """Create the single host admin account (enforced singleton; refuses a second host login)."""
    from sqlalchemy import text
    from .models import HostAdmin, HostAdminAuditLog
    import uuid as _uuid

    norm = email.strip().lower()
    if "@" not in norm or "." not in norm.split("@")[-1]:
        raise click.ClickException("Enter a valid email address")
    if len(password) < 12:
        raise click.ClickException("Host admin password must be at least 12 characters")

    pw_hash = hash_password(password)
    if db.engine.dialect.name == "postgresql":
        try:
            db.session.execute(
                text("SELECT lf_host_create_singleton(:email, :pwh)"),
                {"email": norm, "pwh": pw_hash},
            )
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            raise click.ClickException(f"Could not create host admin (already exists?): {exc}")
    else:
        if db.session.get(HostAdmin, "host") is not None:
            raise click.ClickException("The single host admin account already exists.")
        db.session.add(HostAdmin(id="host", email=norm, password_hash=pw_hash))
        db.session.add(HostAdminAuditLog(id=_uuid.uuid4(), action="host.created_cli", metadata_json={"email": norm}))
        db.session.commit()
    click.echo(f"Host admin created for {norm}. Authenticator-app 2FA setup is required on first login.")


@cli_bp.cli.command("reset-host-2fa")
def reset_host_2fa():
    """Emergency server-only command: clear host 2FA & revoke all host sessions so 2FA can be re-enrolled."""
    from sqlalchemy import text
    from .models import HostAdmin, HostAdminAuditLog, HostAdminRecoveryCode, HostAdminSession
    import uuid as _uuid

    now = utcnow()
    if db.engine.dialect.name == "postgresql":
        db.session.execute(text("SELECT lf_host_reset_2fa(:now)"), {"now": now})
        db.session.commit()
    else:
        h = db.session.get(HostAdmin, "host")
        if not h:
            raise click.ClickException("No host admin account exists yet.")
        h.totp_secret_enc = None
        h.totp_enabled_at = None
        h.last_totp_step = None
        h.failed_attempts = 0
        h.locked_until = None
        HostAdminRecoveryCode.query.delete(synchronize_session=False)
        HostAdminSession.query.filter_by(revoked_at=None).update({"revoked_at": now})
        db.session.add(HostAdminAuditLog(id=_uuid.uuid4(), action="host.2fa_reset_cli", metadata_json={}))
        db.session.commit()
    click.echo("Host 2FA cleared and all active host sessions revoked. Re-enroll on next login.")


@cli_bp.cli.command("generate-vapid-keys")
def generate_vapid_keys():
    """Generate a fresh P-256 VAPID keypair for Web Push (set in Render/env; never commit)."""
    from .web_push import generate_vapid_keypair

    pub, priv = generate_vapid_keypair()
    click.echo(f"VAPID_PUBLIC_KEY={pub}")
    click.echo(f"VAPID_PRIVATE_KEY={priv}")
    click.echo("VAPID_SUBJECT=mailto:your-email@yourdomain.com")
