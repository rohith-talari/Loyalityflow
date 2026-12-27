"""Add owner referral controls (enabled/disabled/reversal) and non-incentivized Google review click log.

Revision ID: 0014_referrals_and_review_clicks
Revises: 0013_account_uniqueness_and_perf
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0014_referrals_and_review_clicks"
down_revision = "0013_account_uniqueness_and_perf"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        bind.execute(
            sa.text(
                "ALTER TABLE loyalty_programs "
                "ADD COLUMN IF NOT EXISTS referrals_enabled BOOLEAN NOT NULL DEFAULT TRUE"
            )
        )
        bind.execute(
            sa.text(
                "ALTER TABLE customer_profiles "
                "ADD COLUMN IF NOT EXISTS referral_code_disabled BOOLEAN NOT NULL DEFAULT FALSE"
            )
        )
        bind.execute(
            sa.text(
                "ALTER TABLE referral_awards "
                "ADD COLUMN IF NOT EXISTS status VARCHAR(16) NOT NULL DEFAULT 'awarded', "
                "ADD COLUMN IF NOT EXISTS reversed_at TIMESTAMPTZ NULL, "
                "ADD COLUMN IF NOT EXISTS reversed_by_staff_id UUID NULL REFERENCES staff(id) ON DELETE SET NULL, "
                "ADD COLUMN IF NOT EXISTS reversal_reason VARCHAR(255) NULL"
            )
        )
        bind.execute(
            sa.text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname = 'ck_referral_award_status'
                    ) THEN
                        ALTER TABLE referral_awards
                        ADD CONSTRAINT ck_referral_award_status CHECK (status IN ('awarded','reversed'));
                    END IF;
                END $$;
                """
            )
        )
        bind.execute(
            sa.text(
                """
                CREATE TABLE IF NOT EXISTS salon_google_review_clicks (
                    id UUID PRIMARY KEY,
                    salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
                    customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                    visit_id UUID NULL REFERENCES visits(id) ON DELETE SET NULL,
                    clicked_at TIMESTAMPTZ NOT NULL,
                    CONSTRAINT fk_review_clicks_salon_customer
                        FOREIGN KEY (salon_id, customer_id)
                        REFERENCES customers(salon_id, id) ON DELETE CASCADE
                )
                """
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_salon_google_review_clicks_salon_id "
                "ON salon_google_review_clicks (salon_id)"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_salon_google_review_clicks_customer_id "
                "ON salon_google_review_clicks (customer_id)"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_salon_google_review_clicks_clicked_at "
                "ON salon_google_review_clicks (clicked_at)"
            )
        )
        bind.execute(sa.text("ALTER TABLE salon_google_review_clicks ENABLE ROW LEVEL SECURITY"))
        bind.execute(sa.text("ALTER TABLE salon_google_review_clicks FORCE ROW LEVEL SECURITY"))
        bind.execute(sa.text("DROP POLICY IF EXISTS rls_salon_google_review_clicks_tenant ON salon_google_review_clicks"))
        bind.execute(
            sa.text(
                "CREATE POLICY rls_salon_google_review_clicks_tenant ON salon_google_review_clicks "
                "USING (salon_id = app_current_salon_id()) "
                "WITH CHECK (salon_id = app_current_salon_id())"
            )
        )
        bind.execute(
            sa.text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'loyalty_app') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE salon_google_review_clicks TO loyalty_app;
                    END IF;
                END $$;
                """
            )
        )
    else:
        with op.batch_alter_table("loyalty_programs") as batch:
            batch.add_column(sa.Column("referrals_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
        with op.batch_alter_table("customer_profiles") as batch:
            batch.add_column(sa.Column("referral_code_disabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        with op.batch_alter_table("referral_awards") as batch:
            batch.add_column(sa.Column("status", sa.String(16), nullable=False, server_default="awarded"))
            batch.add_column(sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True))
            batch.add_column(sa.Column("reversed_by_staff_id", sa.String(36), nullable=True))
            batch.add_column(sa.Column("reversal_reason", sa.String(255), nullable=True))


def downgrade():
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        bind.execute(sa.text("DROP TABLE IF EXISTS salon_google_review_clicks"))
        bind.execute(sa.text("ALTER TABLE referral_awards DROP CONSTRAINT IF EXISTS ck_referral_award_status"))
        bind.execute(
            sa.text(
                "ALTER TABLE referral_awards "
                "DROP COLUMN IF EXISTS reversal_reason, "
                "DROP COLUMN IF EXISTS reversed_by_staff_id, "
                "DROP COLUMN IF EXISTS reversed_at, "
                "DROP COLUMN IF EXISTS status"
            )
        )
        bind.execute(sa.text("ALTER TABLE customer_profiles DROP COLUMN IF EXISTS referral_code_disabled"))
        bind.execute(sa.text("ALTER TABLE loyalty_programs DROP COLUMN IF EXISTS referrals_enabled"))
    else:
        with op.batch_alter_table("referral_awards") as batch:
            batch.drop_column("reversal_reason")
            batch.drop_column("reversed_by_staff_id")
            batch.drop_column("reversed_at")
            batch.drop_column("status")
        with op.batch_alter_table("customer_profiles") as batch:
            batch.drop_column("referral_code_disabled")
        with op.batch_alter_table("loyalty_programs") as batch:
            batch.drop_column("referrals_enabled")
