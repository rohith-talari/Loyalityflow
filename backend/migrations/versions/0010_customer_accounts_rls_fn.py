"""Add narrow SECURITY DEFINER helpers for unified customer_accounts, email-first OTP login,
and salon switching, and remove temporary lf_lookup_default_salon_id().

No passwords and no app.mode bypass.

Revision ID: 0010_customer_accounts_rls_fn
Revises: 0009_kiosk_rls_fn
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0010_customer_accounts_rls_fn"
down_revision = "0009_kiosk_rls_fn"
branch_labels = None
depends_on = None

NEW_FUNCTIONS = (
    "lf_find_salons_by_customer_email(text)",
    "lf_customer_belongs_to_account(uuid, uuid)",
    "lf_create_email_login_code(varchar, varchar, timestamptz, timestamptz)",
    "lf_lookup_email_login_code(varchar)",
    "lf_update_email_login_code(uuid, integer, timestamptz)",
    "lf_insert_customer_refresh(uuid, uuid, uuid, varchar, uuid, varchar, timestamptz, varchar, varchar, timestamptz)",
    "lf_revoke_customer_refresh_family(uuid, timestamptz)",
)


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Remove public default-salon helper now that discovery endpoint is removed.
    bind.execute(sa.text("DROP FUNCTION IF EXISTS lf_lookup_default_salon_id()"))

    # Ensure migrator owner policy exists on customer_auth_codes when migrator is non-superuser.
    row = bind.execute(
        sa.text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    ).one()
    owner_role, owner_super, owner_bypass = row[0], bool(row[1]), bool(row[2])
    if not owner_super and not owner_bypass:
        quoted_owner = bind.dialect.identifier_preparer.quote_identifier(owner_role)
        bind.execute(sa.text("DROP POLICY IF EXISTS rls_customer_auth_codes_definer_owner ON customer_auth_codes"))
        bind.execute(
            sa.text(
                f"CREATE POLICY rls_customer_auth_codes_definer_owner ON customer_auth_codes "
                f"FOR ALL TO {quoted_owner} USING (true) WITH CHECK (true)"
            )
        )

    bind.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION lf_find_salons_by_customer_email(p_email text)
            RETURNS TABLE (salon_id uuid, customer_id uuid, is_active boolean)
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT cp.salon_id, cp.customer_id, c.is_active
              FROM public.customer_profiles cp
              JOIN public.customers c ON c.id = cp.customer_id
              WHERE cp.email = lower(btrim(p_email))
                AND NULLIF(btrim(p_email), '') IS NOT NULL;
            $$;

            CREATE OR REPLACE FUNCTION lf_customer_belongs_to_account(p_account_id uuid, p_salon_id uuid)
            RETURNS TABLE (customer_id uuid, is_active boolean)
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT c.id, c.is_active
              FROM public.customers c
              JOIN public.salons s ON s.id = c.salon_id
              WHERE c.account_id = p_account_id
                AND c.salon_id = p_salon_id
                AND c.is_active = true
                AND s.is_active = true
              LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION lf_create_email_login_code(
              p_email varchar,
              p_code_hash varchar,
              p_expires_at timestamptz,
              p_now timestamptz
            )
            RETURNS uuid
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            DECLARE
              v_id uuid := gen_random_uuid();
            BEGIN
              UPDATE public.customer_auth_codes
              SET consumed_at = p_now
              WHERE salon_id IS NULL
                AND email = lower(btrim(p_email))
                AND purpose = 'login'
                AND consumed_at IS NULL;

              INSERT INTO public.customer_auth_codes (
                id, salon_id, email, purpose, code_hash,
                pending_marketing_ok, pending_sms_ok, pending_terms_accepted,
                attempts, expires_at, created_at
              ) VALUES (
                v_id, NULL, lower(btrim(p_email)), 'login', p_code_hash,
                false, false, false,
                0, p_expires_at, p_now
              );
              RETURN v_id;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_email_login_code(p_email varchar)
            RETURNS TABLE (id uuid, code_hash varchar, attempts integer, expires_at timestamptz)
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            BEGIN
              RETURN QUERY
              SELECT a.id, a.code_hash, a.attempts, a.expires_at
              FROM public.customer_auth_codes a
              WHERE a.salon_id IS NULL
                AND a.email = lower(btrim(p_email))
                AND a.purpose = 'login'
                AND a.consumed_at IS NULL
              ORDER BY a.created_at DESC
              LIMIT 1
              FOR UPDATE;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_update_email_login_code(
              p_id uuid,
              p_attempts integer,
              p_consumed_at timestamptz
            )
            RETURNS void
            LANGUAGE sql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              UPDATE public.customer_auth_codes
              SET attempts = p_attempts,
                  consumed_at = p_consumed_at
              WHERE id = p_id AND salon_id IS NULL;
            $$;

            CREATE OR REPLACE FUNCTION lf_insert_customer_refresh(
              p_customer_id uuid,
              p_account_id uuid,
              p_salon_id uuid,
              p_jti varchar,
              p_family_id uuid,
              p_token_hash varchar,
              p_expires_at timestamptz,
              p_user_agent varchar,
              p_ip_hash varchar,
              p_created_at timestamptz
            )
            RETURNS uuid
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            DECLARE
              v_id uuid := gen_random_uuid();
            BEGIN
              INSERT INTO public.customer_refresh_tokens (
                id, customer_id, account_id, salon_id, jti, family_id, token_hash,
                expires_at, user_agent, ip_hash, created_at
              ) VALUES (
                v_id, p_customer_id, p_account_id, p_salon_id, p_jti, p_family_id, p_token_hash,
                p_expires_at, p_user_agent, p_ip_hash, p_created_at
              );
              RETURN v_id;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_revoke_customer_refresh_family(
              p_family_id uuid,
              p_now timestamptz
            )
            RETURNS void
            LANGUAGE sql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              UPDATE public.customer_refresh_tokens
              SET revoked_at = p_now
              WHERE family_id = p_family_id AND revoked_at IS NULL;
            $$;
            """
        )
    )

    for fn in NEW_FUNCTIONS:
        bind.execute(sa.text(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC"))
        bind.execute(sa.text(f"GRANT EXECUTE ON FUNCTION {fn} TO loyalty_app"))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    for fn in reversed(NEW_FUNCTIONS):
        bind.execute(sa.text(f"DROP FUNCTION IF EXISTS {fn}"))

    bind.execute(sa.text("DROP POLICY IF EXISTS rls_customer_auth_codes_definer_owner ON customer_auth_codes"))

    bind.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION lf_lookup_default_salon_id()
            RETURNS uuid
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT COALESCE(
                (SELECT id FROM public.salons WHERE is_active = true AND name = 'Sharp Studio' ORDER BY created_at ASC LIMIT 1),
                (SELECT id FROM public.salons WHERE is_active = true ORDER BY created_at ASC LIMIT 1)
              );
            $$;
            REVOKE ALL ON FUNCTION lf_lookup_default_salon_id() FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION lf_lookup_default_salon_id() TO loyalty_app;
            """
        )
    )
