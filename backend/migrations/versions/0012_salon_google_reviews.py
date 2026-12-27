"""Add salon_google_reviews table for one-time customer Google review claims and 1/4-badge rewards.

Revision ID: 0012_salon_google_reviews
Revises: 0011_salon_google_review_url
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0012_salon_google_reviews"
down_revision = "0011_salon_google_review_url"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                """
                CREATE TABLE IF NOT EXISTS salon_google_reviews (
                    id uuid PRIMARY KEY,
                    salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
                    customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                    reviewer_name varchar(120) NOT NULL,
                    status varchar(16) NOT NULL DEFAULT 'pending',
                    stamps_awarded integer NOT NULL DEFAULT 0,
                    submitted_at timestamptz NOT NULL DEFAULT now(),
                    reviewed_at timestamptz,
                    reviewed_by_staff_id uuid REFERENCES staff(id) ON DELETE SET NULL,
                    CONSTRAINT uq_salon_google_review_customer UNIQUE (salon_id, customer_id),
                    CONSTRAINT ck_salon_google_review_status CHECK (status IN ('pending', 'approved', 'rejected')),
                    CONSTRAINT ck_salon_google_review_stamps CHECK (stamps_awarded >= 0 AND stamps_awarded <= 1)
                );
                CREATE INDEX IF NOT EXISTS ix_salon_google_reviews_salon_id ON salon_google_reviews (salon_id);
                CREATE INDEX IF NOT EXISTS ix_salon_google_reviews_customer_id ON salon_google_reviews (customer_id);
                ALTER TABLE salon_google_reviews ENABLE ROW LEVEL SECURITY;
                ALTER TABLE salon_google_reviews FORCE ROW LEVEL SECURITY;
                DROP POLICY IF EXISTS rls_salon_google_reviews_tenant ON salon_google_reviews;
                CREATE POLICY rls_salon_google_reviews_tenant ON salon_google_reviews
                    USING (salon_id = app_current_salon_id())
                    WITH CHECK (salon_id = app_current_salon_id());
                GRANT SELECT, INSERT, UPDATE ON TABLE salon_google_reviews TO loyalty_app;
                """
            )
        )
        return

    tables = {r[0] for r in bind.execute(sa.text("SELECT name FROM sqlite_master WHERE type='table'")).all()}
    if "salon_google_reviews" not in tables:
        bind.execute(
            sa.text(
                """
                CREATE TABLE salon_google_reviews (
                    id VARCHAR(36) PRIMARY KEY,
                    salon_id VARCHAR(36) NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
                    customer_id VARCHAR(36) NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                    reviewer_name VARCHAR(120) NOT NULL,
                    status VARCHAR(16) NOT NULL DEFAULT 'pending',
                    stamps_awarded INTEGER NOT NULL DEFAULT 0,
                    submitted_at DATETIME NOT NULL,
                    reviewed_at DATETIME,
                    reviewed_by_staff_id VARCHAR(36) REFERENCES staff(id) ON DELETE SET NULL,
                    UNIQUE (salon_id, customer_id),
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                    CHECK (stamps_awarded >= 0 AND stamps_awarded <= 1)
                )
                """
            )
        )


def downgrade():
    bind = op.get_bind()
    bind.execute(sa.text("DROP TABLE IF EXISTS salon_google_reviews"))
