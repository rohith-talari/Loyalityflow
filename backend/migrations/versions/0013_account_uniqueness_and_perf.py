"""Enforce one card per account per salon, composite tenant FKs, phone-verify index, and drop duplicate indexes.

Revision ID: 0013_account_uniqueness_and_perf
Revises: 0012_salon_google_reviews
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0013_account_uniqueness_and_perf"
down_revision = "0012_salon_google_reviews"
branch_labels = None
depends_on = None

COMPOSITE_FK_TABLES = (
    ("customer_profiles", "fk_customer_profiles_salon_customer"),
    ("visits", "fk_visits_salon_customer"),
    ("stamp_ledger", "fk_stamp_ledger_salon_customer"),
    ("rewards", "fk_rewards_salon_customer"),
    ("customer_badges", "fk_customer_badges_salon_customer"),
    ("consent_records", "fk_consent_records_salon_customer"),
    ("salon_google_reviews", "fk_salon_google_reviews_salon_customer"),
)


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # 1. One card per verified account per salon.
        bind.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_customers_salon_account "
                "ON customers (salon_id, account_id) WHERE account_id IS NOT NULL"
            )
        )
        bind.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_customer_profiles_salon_account "
                "ON customer_profiles (salon_id, account_id) WHERE account_id IS NOT NULL"
            )
        )

        # 2. Composite unique key on customers(salon_id, id) so child tables cannot cross-link salons.
        has_uq = bind.execute(
            sa.text("SELECT 1 FROM pg_constraint WHERE conname = 'uq_customers_salon_id_id'")
        ).first()
        if not has_uq:
            bind.execute(
                sa.text(
                    "ALTER TABLE customers ADD CONSTRAINT uq_customers_salon_id_id UNIQUE (salon_id, id)"
                )
            )

        for tbl, cname in COMPOSITE_FK_TABLES:
            has_fk = bind.execute(
                sa.text("SELECT 1 FROM pg_constraint WHERE conname = :c"),
                {"c": cname},
            ).first()
            if not has_fk:
                bind.execute(
                    sa.text(
                        f"ALTER TABLE {tbl} ADD CONSTRAINT {cname} "
                        f"FOREIGN KEY (salon_id, customer_id) REFERENCES customers (salon_id, id) ON DELETE CASCADE"
                    )
                )

        # 3. Hot-path index for is_phone_verified_for_customer() called on /api/customer/card and summaries.
        bind.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_audit_logs_phone_verify_lookup "
                "ON audit_logs (salon_id, entity_type, entity_id, event_type, created_at DESC)"
            )
        )

        # 4. Drop duplicate non-unique indexes already backed by UNIQUE constraints.
        bind.execute(sa.text("DROP INDEX IF EXISTS ix_customers_member_code"))
        bind.execute(sa.text("DROP INDEX IF EXISTS ix_customer_accounts_email"))
        bind.execute(sa.text("DROP INDEX IF EXISTS ix_rewards_redemption_code"))
        return

    # SQLite unit-test parity for unique partial indexes and hot-path audit index.
    bind.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_customers_salon_account "
            "ON customers (salon_id, account_id) WHERE account_id IS NOT NULL"
        )
    )
    bind.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_customer_profiles_salon_account "
            "ON customer_profiles (salon_id, account_id) WHERE account_id IS NOT NULL"
        )
    )
    bind.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_audit_logs_phone_verify_lookup "
            "ON audit_logs (salon_id, entity_type, entity_id, event_type, created_at)"
        )
    )


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_customers_member_code ON customers (member_code)"))
        bind.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_customer_accounts_email ON customer_accounts (email)"))
        bind.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_rewards_redemption_code ON rewards (redemption_code)"))
        bind.execute(sa.text("DROP INDEX IF EXISTS ix_audit_logs_phone_verify_lookup"))
        for tbl, cname in COMPOSITE_FK_TABLES:
            bind.execute(sa.text(f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {cname}"))
        bind.execute(sa.text("ALTER TABLE customers DROP CONSTRAINT IF EXISTS uq_customers_salon_id_id"))
        bind.execute(sa.text("DROP INDEX IF EXISTS uq_customer_profiles_salon_account"))
        bind.execute(sa.text("DROP INDEX IF EXISTS uq_customers_salon_account"))
        return

    bind.execute(sa.text("DROP INDEX IF EXISTS ix_audit_logs_phone_verify_lookup"))
    bind.execute(sa.text("DROP INDEX IF EXISTS uq_customer_profiles_salon_account"))
    bind.execute(sa.text("DROP INDEX IF EXISTS uq_customers_salon_account"))
