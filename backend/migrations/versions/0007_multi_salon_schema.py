"""Additive multi-salon schema: salon email/address/kiosk hash, owner email codes, customer_accounts,
sort_order, update delivery counts, message priority & shared email quota, and salon_id backfill.

Note: Existing customer rows deliberately stay account_id=NULL until the customer verifies that email by code.
Existing salons keep is_active=True and email_verified_at=NULL (prompted to verify at next login, QR keeps working).

Revision ID: 0007_multi_salon_schema
Revises: 0006_menu_photos_reminders_sms
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op
from app.db_types import GUID, UTCDateTime

revision = "0007_multi_salon_schema"
down_revision = "0006_menu_photos_reminders_sms"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name
    insp = sa.inspect(bind)

    # Frozen explicit DDL (never imports mutable ORM models)
    if not insp.has_table("customer_accounts"):
        op.create_table(
            "customer_accounts",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("email", sa.String(255), nullable=False, unique=True),
            sa.Column("display_name", sa.String(160), nullable=False, server_default=""),
            sa.Column("email_verified_at", UTCDateTime(), nullable=True),
            sa.Column("created_at", UTCDateTime(), nullable=False),
            sa.Column("updated_at", UTCDateTime(), nullable=False),
        )
        op.create_index("ix_customer_accounts_email", "customer_accounts", ["email"], unique=True)

    if not insp.has_table("owner_email_codes"):
        op.create_table(
            "owner_email_codes",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("code_hash", sa.String(64), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", UTCDateTime(), nullable=False),
            sa.Column("consumed_at", UTCDateTime(), nullable=True),
            sa.Column("created_at", UTCDateTime(), nullable=False),
            sa.CheckConstraint("attempts >= 0", name="ck_owner_email_codes_attempts"),
        )
        op.create_index("ix_owner_email_codes_salon_id", "owner_email_codes", ["salon_id"])
        op.create_index("ix_owner_email_codes_staff_id", "owner_email_codes", ["staff_id"])
        op.create_index("ix_owner_email_codes_email", "owner_email_codes", ["email"])
        op.create_index("ix_owner_email_codes_expires_at", "owner_email_codes", ["expires_at"])

    if not insp.has_table("email_quota_usage"):
        op.create_table(
            "email_quota_usage",
            sa.Column("usage_date", sa.Date(), primary_key=True),
            sa.Column("transactional_sent", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("marketing_sent", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("daily_cap", sa.Integer(), nullable=False, server_default="300"),
            sa.Column("updated_at", UTCDateTime(), nullable=False),
            sa.CheckConstraint("transactional_sent >= 0", name="ck_email_quota_tx_nonneg"),
            sa.CheckConstraint("marketing_sent >= 0", name="ck_email_quota_mkt_nonneg"),
            sa.CheckConstraint("daily_cap >= 1", name="ck_email_quota_cap_pos"),
        )

    # salons: address, email, verification timestamp, daily cap, hashed kiosk link
    with op.batch_alter_table("salons") as batch:
        batch.add_column(sa.Column("address", sa.Text(), nullable=True))
        batch.add_column(sa.Column("email", sa.String(255), nullable=True))
        batch.add_column(sa.Column("email_verified_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("daily_email_limit", sa.Integer(), nullable=False, server_default="100"))
        batch.add_column(sa.Column("kiosk_token_hash", sa.String(64), nullable=True))
        batch.add_column(sa.Column("kiosk_token_created_at", UTCDateTime(), nullable=True))
        if dialect != "sqlite":
            batch.create_unique_constraint("uq_salons_kiosk_token_hash", ["kiosk_token_hash"])
            batch.create_check_constraint(
                "ck_salons_daily_email_limit",
                "daily_email_limit >= 1 AND daily_email_limit <= 50000",
            )

    # Backfill salon email from owner staff row (email_verified_at stays NULL so existing owners verify at next login)
    if dialect == "postgresql":
        bind.execute(
            sa.text(
                "UPDATE salons s SET email = sub.email FROM ("
                "  SELECT DISTINCT ON (salon_id) salon_id, email FROM staff "
                "  WHERE role = 'owner' AND salon_id IS NOT NULL ORDER BY salon_id, created_at ASC"
                ") sub WHERE s.id = sub.salon_id AND s.email IS NULL"
            )
        )
    else:
        owners = bind.execute(
            sa.text("SELECT salon_id, email FROM staff WHERE role = 'owner' AND salon_id IS NOT NULL ORDER BY created_at ASC")
        ).fetchall()
        seen_salons = set()
        for sid, email in owners:
            if sid not in seen_salons:
                seen_salons.add(sid)
                bind.execute(
                    sa.text("UPDATE salons SET email = :email WHERE id = :sid AND email IS NULL"),
                    {"email": email, "sid": sid},
                )

    # staff_credentials: add nullable salon_id (NULL only for platform_admin) & backfill from staff
    with op.batch_alter_table("staff_credentials") as batch:
        batch.add_column(sa.Column("salon_id", GUID(), nullable=True))
        batch.create_index("ix_staff_credentials_salon_id", ["salon_id"])
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_staff_credentials_salon_id",
                "salons",
                ["salon_id"],
                ["id"],
                ondelete="CASCADE",
            )
    bind.execute(
        sa.text(
            "UPDATE staff_credentials SET salon_id = ("
            "  SELECT s.salon_id FROM staff s WHERE s.id = staff_credentials.staff_id"
            ") WHERE salon_id IS NULL"
        )
    )

    # refresh_tokens: add nullable salon_id (NULL only for platform_admin) & backfill from staff
    with op.batch_alter_table("refresh_tokens") as batch:
        batch.add_column(sa.Column("salon_id", GUID(), nullable=True))
        batch.create_index("ix_refresh_tokens_salon_id", ["salon_id"])
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_refresh_tokens_salon_id",
                "salons",
                ["salon_id"],
                ["id"],
                ondelete="CASCADE",
            )
    bind.execute(
        sa.text(
            "UPDATE refresh_tokens SET salon_id = ("
            "  SELECT s.salon_id FROM staff s WHERE s.id = refresh_tokens.staff_id"
            ") WHERE salon_id IS NULL"
        )
    )

    # customers & customer_profiles: nullable account_id (linked ONLY after email verification by code)
    with op.batch_alter_table("customers") as batch:
        batch.add_column(sa.Column("account_id", GUID(), nullable=True))
        batch.create_index("ix_customers_account_id", ["account_id"])
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_customers_account_id",
                "customer_accounts",
                ["account_id"],
                ["id"],
                ondelete="SET NULL",
            )

    with op.batch_alter_table("customer_profiles") as batch:
        batch.add_column(sa.Column("account_id", GUID(), nullable=True))
        batch.create_index("ix_customer_profiles_account_id", ["account_id"])
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_customer_profiles_account_id",
                "customer_accounts",
                ["account_id"],
                ["id"],
                ondelete="SET NULL",
            )

    # customer_auth_codes: allow nullable salon_id for email-first login codes
    with op.batch_alter_table("customer_auth_codes") as batch:
        batch.alter_column("salon_id", existing_type=GUID(), nullable=True)

    # customer_refresh_tokens: add account_id + salon_id (backfilled from customers), allow nullable customer_id
    with op.batch_alter_table("customer_refresh_tokens") as batch:
        batch.alter_column("customer_id", existing_type=GUID(), nullable=True)
        batch.add_column(sa.Column("account_id", GUID(), nullable=True))
        batch.add_column(sa.Column("salon_id", GUID(), nullable=True))
        batch.create_index("ix_customer_refresh_tokens_account_id", ["account_id"])
        batch.create_index("ix_customer_refresh_tokens_salon_id", ["salon_id"])
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_customer_refresh_tokens_account_id",
                "customer_accounts",
                ["account_id"],
                ["id"],
                ondelete="CASCADE",
            )
            batch.create_foreign_key(
                "fk_customer_refresh_tokens_salon_id",
                "salons",
                ["salon_id"],
                ["id"],
                ondelete="CASCADE",
            )
    bind.execute(
        sa.text(
            "UPDATE customer_refresh_tokens SET salon_id = ("
            "  SELECT c.salon_id FROM customers c WHERE c.id = customer_refresh_tokens.customer_id"
            ") WHERE customer_id IS NOT NULL AND salon_id IS NULL"
        )
    )

    # salon_services: sort_order for owner menu ordering
    with op.batch_alter_table("salon_services") as batch:
        batch.add_column(sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"))

    # salon_updates: status + delivery counts
    with op.batch_alter_table("salon_updates") as batch:
        batch.add_column(sa.Column("status", sa.String(16), nullable=False, server_default="published"))
        batch.add_column(sa.Column("queued_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("suppressed_count", sa.Integer(), nullable=False, server_default="0"))
        if dialect != "sqlite":
            batch.create_check_constraint(
                "ck_salon_updates_status",
                "status IN ('draft','published','queued','sending','sent','partial')",
            )

    # messages: priority (transactional vs marketing), update_id FK, provider_message_id
    with op.batch_alter_table("messages") as batch:
        batch.add_column(sa.Column("priority", sa.String(16), nullable=False, server_default="marketing"))
        batch.add_column(sa.Column("update_id", GUID(), nullable=True))
        batch.add_column(sa.Column("provider_message_id", sa.String(128), nullable=True))
        batch.create_index("ix_messages_update_id", ["update_id"])
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_messages_update_id",
                "salon_updates",
                ["update_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_check_constraint(
                "ck_messages_priority",
                "priority IN ('transactional','marketing')",
            )


def downgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    with op.batch_alter_table("messages") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_messages_priority", type_="check")
            batch.drop_constraint("fk_messages_update_id", type_="foreignkey")
        batch.drop_index("ix_messages_update_id")
        batch.drop_column("provider_message_id")
        batch.drop_column("update_id")
        batch.drop_column("priority")

    with op.batch_alter_table("salon_updates") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_salon_updates_status", type_="check")
        batch.drop_column("suppressed_count")
        batch.drop_column("failed_count")
        batch.drop_column("sent_count")
        batch.drop_column("queued_count")
        batch.drop_column("status")

    with op.batch_alter_table("salon_services") as batch:
        batch.drop_column("sort_order")

    bind.execute(sa.text("DELETE FROM customer_refresh_tokens WHERE customer_id IS NULL"))
    with op.batch_alter_table("customer_refresh_tokens") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_customer_refresh_tokens_salon_id", type_="foreignkey")
            batch.drop_constraint("fk_customer_refresh_tokens_account_id", type_="foreignkey")
        batch.drop_index("ix_customer_refresh_tokens_salon_id")
        batch.drop_index("ix_customer_refresh_tokens_account_id")
        batch.drop_column("salon_id")
        batch.drop_column("account_id")
        batch.alter_column("customer_id", existing_type=GUID(), nullable=False)

    bind.execute(sa.text("DELETE FROM customer_auth_codes WHERE salon_id IS NULL"))
    with op.batch_alter_table("customer_auth_codes") as batch:
        batch.alter_column("salon_id", existing_type=GUID(), nullable=False)

    with op.batch_alter_table("customer_profiles") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_customer_profiles_account_id", type_="foreignkey")
        batch.drop_index("ix_customer_profiles_account_id")
        batch.drop_column("account_id")

    with op.batch_alter_table("customers") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_customers_account_id", type_="foreignkey")
        batch.drop_index("ix_customers_account_id")
        batch.drop_column("account_id")

    with op.batch_alter_table("refresh_tokens") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_refresh_tokens_salon_id", type_="foreignkey")
        batch.drop_index("ix_refresh_tokens_salon_id")
        batch.drop_column("salon_id")

    with op.batch_alter_table("staff_credentials") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_staff_credentials_salon_id", type_="foreignkey")
        batch.drop_index("ix_staff_credentials_salon_id")
        batch.drop_column("salon_id")

    with op.batch_alter_table("salons") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_salons_daily_email_limit", type_="check")
            batch.drop_constraint("uq_salons_kiosk_token_hash", type_="unique")
        batch.drop_column("kiosk_token_created_at")
        batch.drop_column("kiosk_token_hash")
        batch.drop_column("daily_email_limit")
        batch.drop_column("email_verified_at")
        batch.drop_column("email")
        batch.drop_column("address")

    op.drop_table("email_quota_usage")
    op.drop_table("owner_email_codes")
    op.drop_table("customer_accounts")
