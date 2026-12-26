"""Add narrow SECURITY DEFINER helper to resolve a salon by hashed kiosk display token.

No passwords and no app.mode bypass. Strictly returns (id, is_active) for an exact SHA-256 hash match.

Revision ID: 0009_kiosk_rls_fn
Revises: 0008_postgres_rls
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0009_kiosk_rls_fn"
down_revision = "0008_postgres_rls"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    bind.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION lf_lookup_salon_by_kiosk_hash(p_hash varchar)
            RETURNS TABLE (id uuid, is_active boolean)
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT s.id, s.is_active
              FROM public.salons s
              WHERE s.kiosk_token_hash = p_hash
                AND NULLIF(p_hash, '') IS NOT NULL
              LIMIT 1;
            $$;
            REVOKE ALL ON FUNCTION lf_lookup_salon_by_kiosk_hash(varchar) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION lf_lookup_salon_by_kiosk_hash(varchar) TO loyalty_app;
            """
        )
    )


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    bind.execute(sa.text("DROP FUNCTION IF EXISTS lf_lookup_salon_by_kiosk_hash(varchar)"))
