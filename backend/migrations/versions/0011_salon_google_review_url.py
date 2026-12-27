"""Add optional google_review_url column to salons for post-badge Google review prompts.

Revision ID: 0011_salon_google_review_url
Revises: 0010_customer_accounts_rls_fn
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0011_salon_google_review_url"
down_revision = "0010_customer_accounts_rls_fn"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("ALTER TABLE salons ADD COLUMN IF NOT EXISTS google_review_url VARCHAR(500)"))
        bind.execute(sa.text("ALTER TABLE salons DROP CONSTRAINT IF EXISTS ck_salons_google_review_url"))
        bind.execute(
            sa.text(
                "ALTER TABLE salons ADD CONSTRAINT ck_salons_google_review_url "
                "CHECK (google_review_url IS NULL OR google_review_url LIKE 'https://%')"
            )
        )
        return

    cols = {r[1] for r in bind.execute(sa.text("PRAGMA table_info(salons)")).all()}
    if "google_review_url" not in cols:
        op.add_column("salons", sa.Column("google_review_url", sa.String(length=500), nullable=True))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("ALTER TABLE salons DROP CONSTRAINT IF EXISTS ck_salons_google_review_url"))
        bind.execute(sa.text("ALTER TABLE salons DROP COLUMN IF EXISTS google_review_url"))
        return

    with op.batch_alter_table("salons") as batch_op:
        batch_op.drop_column("google_review_url")
