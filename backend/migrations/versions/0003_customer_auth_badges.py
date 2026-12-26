"""Customer email-OTP auth tables, refresh tokens, email_verified_at, and permanent customer_badges.

Revision ID: 0003_customer_auth_badges
Revises: 0002_qr_member_code_badge
Create Date: 2026-12-26
"""
import uuid
from datetime import datetime, timezone
from alembic import op
import sqlalchemy as sa
from app.db_types import GUID, UTCDateTime

revision = "0003_customer_auth_badges"
down_revision = "0002_qr_member_code_badge"
branch_labels = None
depends_on = None

_THRESHOLDS = (
    (0, "Bronze"),
    (4, "Silver"),
    (8, "Gold"),
    (16, "VIP"),
)


def upgrade():
    op.add_column("customer_profiles", sa.Column("email_verified_at", UTCDateTime(), nullable=True))

    op.create_table(
        "customer_badges",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("badge", sa.String(16), nullable=False),
        sa.Column("source_visit_id", GUID(), sa.ForeignKey("visits.id", ondelete="SET NULL"), nullable=True),
        sa.Column("unlocked_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("customer_id", "badge", name="uq_customer_badges_customer_badge"),
        sa.CheckConstraint("badge IN ('Bronze','Silver','Gold','VIP')", name="ck_customer_badges_name"),
    )
    op.create_index("ix_customer_badges_customer_id", "customer_badges", ["customer_id"])
    op.create_index("ix_customer_badges_salon_id", "customer_badges", ["salon_id"])
    op.create_index("ix_customer_badges_salon_badge", "customer_badges", ["salon_id", "badge"])

    op.create_table(
        "customer_auth_codes",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("pending_name", sa.String(160), nullable=True),
        sa.Column("pending_phone", sa.String(32), nullable=True),
        sa.Column("pending_birthday", sa.Date(), nullable=True),
        sa.Column("pending_ref_code", sa.String(16), nullable=True),
        sa.Column("pending_marketing_ok", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("pending_terms_accepted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("claim_customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("consumed_at", UTCDateTime(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("purpose IN ('signup','login','claim')", name="ck_customer_auth_codes_purpose"),
        sa.CheckConstraint("attempts >= 0", name="ck_customer_auth_codes_attempts"),
    )
    op.create_index("ix_customer_auth_codes_salon_id", "customer_auth_codes", ["salon_id"])
    op.create_index("ix_customer_auth_codes_email", "customer_auth_codes", ["email"])
    op.create_index("ix_customer_auth_codes_expires_at", "customer_auth_codes", ["expires_at"])
    op.create_index(
        "ix_customer_auth_codes_lookup",
        "customer_auth_codes",
        ["salon_id", "email", "purpose", "created_at"],
    )

    op.create_table(
        "customer_refresh_tokens",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("jti", sa.String(64), nullable=False, unique=True),
        sa.Column("family_id", GUID(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("revoked_at", UTCDateTime(), nullable=True),
        sa.Column("replaced_by_jti", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column("ip_hash", sa.String(64), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
    )
    op.create_index("ix_customer_refresh_tokens_customer_id", "customer_refresh_tokens", ["customer_id"])
    op.create_index("ix_customer_refresh_tokens_jti", "customer_refresh_tokens", ["jti"])
    op.create_index("ix_customer_refresh_tokens_family_id", "customer_refresh_tokens", ["family_id"])
    op.create_index("ix_customer_refresh_tokens_expires_at", "customer_refresh_tokens", ["expires_at"])

    # Backfill permanent customer_badges for every existing customer.
    bind = op.get_bind()
    customers = bind.execute(
        sa.text("SELECT id, salon_id, lifetime_stamps, created_at FROM customers")
    ).fetchall()
    now_utc = datetime.now(timezone.utc)
    dialect = bind.dialect.name
    for cid, sid, lifetime_stamps, created_at in customers:
        lt = max(0, int(lifetime_stamps or 0))
        unlocked_at = created_at or now_utc
        for threshold, name in _THRESHOLDS:
            if lt >= threshold:
                badge_id = uuid.uuid4() if dialect == "postgresql" else str(uuid.uuid4())
                bind.execute(
                    sa.text(
                        "INSERT INTO customer_badges (id, customer_id, salon_id, badge, unlocked_at) "
                        "VALUES (:id, :cid, :sid, :badge, :unlocked_at)"
                    ),
                    {
                        "id": badge_id,
                        "cid": cid,
                        "sid": sid,
                        "badge": name,
                        "unlocked_at": unlocked_at,
                    },
                )


def downgrade():
    op.drop_table("customer_refresh_tokens")
    op.drop_table("customer_auth_codes")
    op.drop_table("customer_badges")
    op.drop_column("customer_profiles", "email_verified_at")
