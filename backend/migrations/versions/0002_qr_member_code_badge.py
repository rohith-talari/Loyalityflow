"""60-minute rotating salon QR windows, immutable customer member_code, and loyalty badges.

Revision ID: 0002_rotating_qr_member_code_badge
Revises: 0001_initial_schema
Create Date: 2026-12-26
"""
import re
import secrets
from datetime import timedelta
from alembic import op
import sqlalchemy as sa
from app.db_types import UTCDateTime

revision = "0002_qr_member_code_badge"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def _prefix(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", name or "").upper()
    return (cleaned[:4] or "SLN").ljust(3, "X")


def _badge_for(lifetime: int) -> str:
    if lifetime >= 16:
        return "VIP"
    if lifetime >= 8:
        return "Gold"
    if lifetime >= 4:
        return "Silver"
    return "Bronze"


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    # --- daily_qrs: transition from once-per-day unique to 60-minute rolling windows ---
    with op.batch_alter_table("daily_qrs") as batch:
        batch.add_column(sa.Column("window_start", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("expires_at", UTCDateTime(), nullable=True))

    qrs = bind.execute(sa.text("SELECT id, created_at FROM daily_qrs")).fetchall()
    for row_id, created_at in qrs:
        exp = created_at + timedelta(minutes=60) if created_at else None
        bind.execute(
            sa.text("UPDATE daily_qrs SET window_start = :ws, expires_at = :ex WHERE id = :id"),
            {"ws": created_at, "ex": exp, "id": row_id},
        )

    with op.batch_alter_table("daily_qrs") as batch:
        batch.drop_constraint("uq_daily_qr_salon_date", type_="unique")
        batch.create_unique_constraint("uq_daily_qr_salon_window", ["salon_id", "window_start"])
        batch.create_index("ix_daily_qrs_expires_at", ["expires_at"])
        batch.create_index("ix_daily_qrs_salon_status_expires", ["salon_id", "status", "expires_at"])

    # --- customers: dedicated immutable member_code + lifetime_stamps + loyalty_badge ---
    with op.batch_alter_table("customers") as batch:
        batch.add_column(sa.Column("member_code", sa.String(40), nullable=True))
        batch.add_column(sa.Column("lifetime_stamps", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("loyalty_badge", sa.String(32), nullable=False, server_default="Bronze"))

    salon_names = {
        str(sid): name for sid, name in bind.execute(sa.text("SELECT id, name FROM salons")).fetchall()
    }
    used_codes: set[str] = set()
    customers = bind.execute(
        sa.text("SELECT id, salon_id, stamps_balance FROM customers")
    ).fetchall()
    for cid, sid, stamps_balance in customers:
        pref = _prefix(salon_names.get(str(sid), "SLN"))
        code = f"CUST-{pref}-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        while code in used_codes:
            code = f"CUST-{pref}-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        used_codes.add(code)

        earned = bind.execute(
            sa.text(
                "SELECT COALESCE(SUM(delta), 0) FROM stamp_ledger "
                "WHERE customer_id = :cid AND entry_type IN ('visit_stamp', 'referral_bonus')"
            ),
            {"cid": cid},
        ).scalar()
        lifetime = max(int(earned or 0), int(stamps_balance or 0))
        badge = _badge_for(lifetime)
        bind.execute(
            sa.text(
                "UPDATE customers SET member_code = :mc, lifetime_stamps = :lt, loyalty_badge = :lb "
                "WHERE id = :cid"
            ),
            {"mc": code, "lt": lifetime, "lb": badge, "cid": cid},
        )

    with op.batch_alter_table("customers") as batch:
        batch.alter_column("member_code", existing_type=sa.String(40), nullable=False)
        batch.create_unique_constraint("uq_customers_member_code", ["member_code"])
        batch.create_index("ix_customers_member_code", ["member_code"])
        if dialect != "sqlite":
            batch.create_check_constraint("ck_customers_lifetime_nonneg", "lifetime_stamps >= 0")


def downgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    with op.batch_alter_table("customers") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_customers_lifetime_nonneg", type_="check")
        batch.drop_index("ix_customers_member_code")
        batch.drop_constraint("uq_customers_member_code", type_="unique")
        batch.drop_column("loyalty_badge")
        batch.drop_column("lifetime_stamps")
        batch.drop_column("member_code")

    # Collapse multiple intraday windows per (salon_id, local_date) before restoring legacy unique constraint.
    if dialect == "postgresql":
        bind.execute(
            sa.text(
                """
                UPDATE visits v
                SET daily_qr_id = keep.id
                FROM daily_qrs old
                JOIN (
                    SELECT DISTINCT ON (salon_id, local_date) id, salon_id, local_date
                    FROM daily_qrs
                    ORDER BY salon_id, local_date, created_at DESC, id DESC
                ) keep ON keep.salon_id = old.salon_id AND keep.local_date = old.local_date
                WHERE v.daily_qr_id = old.id AND old.id <> keep.id
                """
            )
        )
        bind.execute(
            sa.text(
                """
                DELETE FROM daily_qrs
                WHERE id NOT IN (
                    SELECT DISTINCT ON (salon_id, local_date) id
                    FROM daily_qrs
                    ORDER BY salon_id, local_date, created_at DESC, id DESC
                )
                """
            )
        )

    with op.batch_alter_table("daily_qrs") as batch:
        batch.drop_index("ix_daily_qrs_salon_status_expires")
        batch.drop_index("ix_daily_qrs_expires_at")
        batch.drop_constraint("uq_daily_qr_salon_window", type_="unique")
        batch.create_unique_constraint("uq_daily_qr_salon_date", ["salon_id", "local_date"])
        batch.drop_column("expires_at")
        batch.drop_column("window_start")
