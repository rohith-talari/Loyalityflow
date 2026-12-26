"""Initial production schema for LoyaltyFlow with PostgreSQL immutability triggers.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-25
"""
from alembic import op
import sqlalchemy as sa
from app.db_types import GUID, JSONType, UTCDateTime

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    op.create_table(
        "salons",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("cooldown_hours", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("pending_session_seconds", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("require_pending_checkin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("birthday_emails_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("winback_emails_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("winback_days", sa.Integer(), nullable=False, server_default="45"),
        sa.Column("email_from_name", sa.String(120), nullable=True),
        sa.Column("reply_to_email", sa.String(255), nullable=True),
        sa.Column("privacy_policy_version", sa.String(32), nullable=False, server_default="2026-01"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("cooldown_hours >= 0 AND cooldown_hours <= 168", name="ck_salons_cooldown_range"),
        sa.CheckConstraint("pending_session_seconds >= 15 AND pending_session_seconds <= 600", name="ck_salons_pending_ttl"),
        sa.CheckConstraint("winback_days >= 1 AND winback_days <= 365", name="ck_salons_winback_days"),
    )

    op.create_table(
        "staff",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("full_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("role", sa.String(24), nullable=False, server_default="staff"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("role IN ('platform_admin','owner','manager','receptionist','staff')", name="ck_staff_role"),
        sa.CheckConstraint(
            "(role = 'platform_admin' AND salon_id IS NULL) OR (role <> 'platform_admin' AND salon_id IS NOT NULL)",
            name="ck_staff_salon_scope",
        ),
    )
    op.create_index("ix_staff_salon_id", "staff", ["salon_id"])
    op.create_index("ix_staff_email", "staff", ["email"])

    op.create_table(
        "staff_credentials",
        sa.Column("staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("password_changed_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
    )
    op.create_index("ix_staff_credentials_email", "staff_credentials", ["email"])

    op.create_table(
        "refresh_tokens",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False),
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
    op.create_index("ix_refresh_tokens_staff_id", "refresh_tokens", ["staff_id"])
    op.create_index("ix_refresh_tokens_jti", "refresh_tokens", ["jti"])
    op.create_index("ix_refresh_tokens_family_id", "refresh_tokens", ["family_id"])
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"])

    op.create_table(
        "customers",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("member_token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("stamps_balance", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("stamps_balance >= 0", name="ck_customers_stamps_nonneg"),
        sa.CheckConstraint("token_version >= 1", name="ck_customers_token_version"),
    )
    op.create_index("ix_customers_salon_id", "customers", ["salon_id"])

    op.create_table(
        "member_token_history",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_version", sa.Integer(), nullable=False),
        sa.Column("revoked_reason", sa.String(160), nullable=False, server_default="reissued"),
        sa.Column("reissued_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revoked_at", UTCDateTime(), nullable=False),
    )
    op.create_index("ix_member_token_history_salon_id", "member_token_history", ["salon_id"])
    op.create_index("ix_member_token_history_customer_id", "member_token_history", ["customer_id"])

    op.create_table(
        "customer_profiles",
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(32), nullable=True),
        sa.Column("birthday", sa.Date(), nullable=True),
        sa.Column("marketing_ok", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("opted_out_at", UTCDateTime(), nullable=True),
        sa.Column("opt_out_reason", sa.String(160), nullable=True),
        sa.Column("terms_accepted_at", UTCDateTime(), nullable=True),
        sa.Column("privacy_version", sa.String(32), nullable=False, server_default="2026-01"),
        sa.Column("referral_code", sa.String(16), nullable=False, unique=True),
        sa.Column("referred_by", GUID(), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("salon_id", "email", name="uq_customer_profile_salon_email"),
        sa.CheckConstraint("referred_by IS NULL OR referred_by <> customer_id", name="ck_no_self_referral"),
    )
    op.create_index("ix_customer_profiles_salon_id", "customer_profiles", ["salon_id"])
    op.create_index("ix_customer_profiles_phone", "customer_profiles", ["phone"])

    op.create_table(
        "consent_records",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("policy_version", sa.String(32), nullable=False, server_default="2026-01"),
        sa.Column("note", sa.String(255), nullable=True),
        sa.Column("ip_hash", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(255), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("channel IN ('email','sms','terms')", name="ck_consent_channel"),
        sa.CheckConstraint("action IN ('opt_in','opt_out','accepted')", name="ck_consent_action"),
    )
    op.create_index("ix_consent_records_salon_id", "consent_records", ["salon_id"])
    op.create_index("ix_consent_records_customer_id", "consent_records", ["customer_id"])

    op.create_table(
        "loyalty_programs",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("stamps_required", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("reward_name", sa.String(160), nullable=False, server_default="Free service"),
        sa.Column("reward_validity_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("referral_bonus_stamps", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("stamps_required >= 2 AND stamps_required <= 50", name="ck_program_stamps_required"),
        sa.CheckConstraint("reward_validity_days >= 1 AND reward_validity_days <= 365", name="ck_program_validity_days"),
        sa.CheckConstraint("referral_bonus_stamps >= 0 AND referral_bonus_stamps <= 10", name="ck_program_ref_bonus"),
    )

    op.create_table(
        "daily_qrs",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("rotated_at", UTCDateTime(), nullable=True),
        sa.UniqueConstraint("salon_id", "local_date", name="uq_daily_qr_salon_date"),
        sa.CheckConstraint("status IN ('active','expired')", name="ck_daily_qr_status"),
    )
    op.create_index("ix_daily_qrs_salon_id", "daily_qrs", ["salon_id"])

    op.create_table(
        "visits",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("daily_qr_id", GUID(), sa.ForeignKey("daily_qrs.id"), nullable=False),
        sa.Column("challenge_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("source", sa.String(16), nullable=False, server_default="daily_qr"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("approved_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("rejected_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("rejection_reason", sa.String(255), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("approved_at", UTCDateTime(), nullable=True),
        sa.Column("rejected_at", UTCDateTime(), nullable=True),
        sa.CheckConstraint("source IN ('daily_qr','staff_scan')", name="ck_visit_source"),
        sa.CheckConstraint("status IN ('pending','approved','rejected','expired')", name="ck_visit_status"),
    )
    op.create_index("ix_visits_salon_id", "visits", ["salon_id"])
    op.create_index("ix_visits_customer_id", "visits", ["customer_id"])
    op.create_index("ix_visits_expires_at", "visits", ["expires_at"])
    op.create_index("ix_visit_customer_salon_status_approved", "visits", ["customer_id", "salon_id", "status", "approved_at"])
    op.create_index("ix_visit_customer_salon_created", "visits", ["customer_id", "salon_id", "created_at"])

    op.create_table(
        "stamp_ledger",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("visit_id", GUID(), sa.ForeignKey("visits.id"), nullable=True),
        sa.Column("entry_type", sa.String(24), nullable=False, server_default="visit_stamp"),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("metadata_json", JSONType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("customer_id", "visit_id", "entry_type", name="uq_ledger_customer_visit_type"),
        sa.CheckConstraint("balance_after >= 0", name="ck_stamp_ledger_balance_nonneg"),
        sa.CheckConstraint(
            "entry_type IN ('visit_stamp','referral_bonus','reward_unlock','adjustment')",
            name="ck_stamp_ledger_entry_type",
        ),
    )
    op.create_index("ix_stamp_ledger_salon_id", "stamp_ledger", ["salon_id"])
    op.create_index("ix_stamp_ledger_customer_id", "stamp_ledger", ["customer_id"])
    op.create_index("ix_stamp_ledger_visit_id", "stamp_ledger", ["visit_id"])

    op.create_table(
        "referral_awards",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("referrer_customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("referred_customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("source_visit_id", GUID(), sa.ForeignKey("visits.id"), nullable=False, unique=True),
        sa.Column("bonus_stamps", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("awarded_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("referrer_customer_id <> referred_customer_id", name="ck_referral_not_self"),
        sa.CheckConstraint("bonus_stamps >= 1", name="ck_referral_bonus_pos"),
    )
    op.create_index("ix_referral_awards_salon_id", "referral_awards", ["salon_id"])
    op.create_index("ix_referral_awards_referrer_customer_id", "referral_awards", ["referrer_customer_id"])

    op.create_table(
        "rewards",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_visit_id", GUID(), sa.ForeignKey("visits.id"), nullable=True),
        sa.Column("source_type", sa.String(24), nullable=False, server_default="visit"),
        sa.Column("reward_name", sa.String(160), nullable=False),
        sa.Column("redemption_code", sa.String(24), nullable=False, unique=True),
        sa.Column("redemption_token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="available"),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("redeemed_at", UTCDateTime(), nullable=True),
        sa.Column("redeemed_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("voided_at", UTCDateTime(), nullable=True),
        sa.Column("voided_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("void_reason", sa.String(255), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("status IN ('available','redeemed','voided','expired')", name="ck_rewards_status"),
        sa.CheckConstraint("source_type IN ('visit','referral_bonus','manual')", name="ck_rewards_source_type"),
    )
    op.create_index("ix_rewards_salon_id", "rewards", ["salon_id"])
    op.create_index("ix_rewards_customer_id", "rewards", ["customer_id"])
    op.create_index("ix_rewards_source_visit_id", "rewards", ["source_visit_id"])
    op.create_index("ix_rewards_redemption_code", "rewards", ["redemption_code"])
    op.create_index("ix_rewards_salon_status_expires", "rewards", ["salon_id", "status", "expires_at"])

    op.create_table(
        "messages",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", GUID(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False, server_default="A note from your salon"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(255), nullable=True),
        sa.Column("sent_at", UTCDateTime(), nullable=True),
        sa.Column("suppressed_at", UTCDateTime(), nullable=True),
        sa.Column("suppression_reason", sa.String(120), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("customer_id", "key", name="uq_messages_customer_key"),
        sa.CheckConstraint("kind IN ('birthday','winback')", name="ck_messages_kind"),
        sa.CheckConstraint("status IN ('queued','sent','suppressed','failed')", name="ck_messages_status"),
    )
    op.create_index("ix_messages_salon_id", "messages", ["salon_id"])
    op.create_index("ix_messages_customer_id", "messages", ["customer_id"])

    op.create_table(
        "idempotency_keys",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_body", JSONType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.UniqueConstraint("salon_id", "scope", "key", name="uq_idempotency_salon_scope_key"),
    )
    op.create_index("ix_idempotency_keys_salon_id", "idempotency_keys", ["salon_id"])
    op.create_index("ix_idempotency_keys_expires_at", "idempotency_keys", ["expires_at"])

    op.create_table(
        "audit_logs",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_type", sa.String(16), nullable=False, server_default="system"),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(48), nullable=True),
        sa.Column("entity_id", GUID(), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("metadata_json", JSONType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("actor_type IN ('staff','customer','system','webhook')", name="ck_audit_actor_type"),
    )
    op.create_index("ix_audit_logs_salon_id", "audit_logs", ["salon_id"])
    op.create_index("ix_audit_logs_event_type", "audit_logs", ["event_type"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])

    if dialect == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION prevent_immutable_mutation()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              RAISE EXCEPTION 'Table % is append-only and cannot be modified via %', TG_TABLE_NAME, TG_OP;
            END;
            $$;
            """
        )
        for tbl in ("audit_logs", "stamp_ledger", "consent_records"):
            op.execute(
                f"CREATE TRIGGER trg_{tbl}_immutable BEFORE UPDATE OR DELETE ON {tbl} "
                "FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();"
            )


def downgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        for tbl in ("audit_logs", "stamp_ledger", "consent_records"):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_immutable ON {tbl}")
        op.execute("DROP FUNCTION IF EXISTS prevent_immutable_mutation()")

    for tbl in (
        "audit_logs",
        "idempotency_keys",
        "messages",
        "rewards",
        "referral_awards",
        "stamp_ledger",
        "visits",
        "daily_qrs",
        "loyalty_programs",
        "consent_records",
        "customer_profiles",
        "member_token_history",
        "customers",
        "refresh_tokens",
        "staff_credentials",
        "staff",
        "salons",
    ):
        op.drop_table(tbl)
