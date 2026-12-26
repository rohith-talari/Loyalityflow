"""PostgreSQL Row-Level Security (RLS) on every salon-owned table and salons itself.

- Role `loyalty_app` is created NOLOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOINHERIT, NOBYPASSRLS
  with NO password in this migration (runtime password is provisioned from env by scripts/ensure_app_role.py).
- NO `app.mode` value exists or can bypass isolation.
- Policies enforce strict tenant matching via `app_current_salon_id()`.
- Narrow SECURITY DEFINER functions (SET search_path = pg_catalog, public) handle pre-tenant lookups
  (login, token refresh, card token, opt-out webhook, active-salon iteration, platform_admin salon list,
  and My Salons bound to app.account_id).

Revision ID: 0008_postgres_rls
Revises: 0007_multi_salon_schema
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

revision = "0008_postgres_rls"
down_revision = "0007_multi_salon_schema"
branch_labels = None
depends_on = None

# Every table with a salon_id column (23 tables).
SALON_SCOPED_TABLES = (
    "loyalty_programs",
    "daily_qrs",
    "staff",
    "staff_credentials",
    "refresh_tokens",
    "owner_email_codes",
    "customers",
    "member_token_history",
    "customer_profiles",
    "customer_badges",
    "customer_auth_codes",
    "customer_refresh_tokens",
    "consent_records",
    "visits",
    "stamp_ledger",
    "referral_awards",
    "rewards",
    "messages",
    "idempotency_keys",
    "audit_logs",
    "salon_services",
    "salon_menu_photos",
    "salon_updates",
)

APPEND_ONLY_TABLES = frozenset({"audit_logs", "stamp_ledger", "consent_records"})
GLOBAL_TABLES_RW = ("customer_accounts", "email_quota_usage")

# Subset touched by SECURITY DEFINER functions (only needs owner policy when migrator is non-superuser).
DEFINER_TABLES = (
    "salons",
    "staff",
    "staff_credentials",
    "refresh_tokens",
    "customers",
    "customer_profiles",
    "customer_refresh_tokens",
    "idempotency_keys",
    "audit_logs",
)

HELPER_FUNCTIONS = (
    "app_current_salon_id()",
    "app_current_account_id()",
    "lf_salon_exists(uuid)",
    "lf_list_active_salon_ids()",
    "lf_lookup_default_salon_id()",
    "lf_lookup_staff_login(text)",
    "lf_lookup_staff_by_id(uuid)",
    "lf_insert_refresh_token(uuid, uuid, varchar, uuid, varchar, timestamptz, varchar, varchar, timestamptz)",
    "lf_lookup_staff_refresh(varchar)",
    "lf_rotate_or_revoke_staff_refresh(uuid, uuid, timestamptz, varchar, boolean)",
    "lf_update_staff_password(uuid, varchar, timestamptz)",
    "lf_insert_system_audit(uuid, varchar, varchar, varchar, uuid, varchar, jsonb)",
    "lf_create_salon(varchar, varchar, integer)",
    "lf_admin_list_salons(uuid, boolean)",
    "lf_lookup_customer_by_token_hash(varchar)",
    "lf_lookup_customer_refresh(varchar)",
    "lf_member_code_exists(varchar)",
    "lf_referral_code_exists(varchar)",
    "lf_find_salons_for_opt_out(text, text)",
    "lf_cleanup_null_idempotency_keys(timestamptz)",
    "lf_my_salons()",
)


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Create non-superuser, NOBYPASSRLS runtime role (NO password in migration).
    #    Managed Postgres owners (e.g. Neon's neondb_owner) are non-superuser, and PostgreSQL rejects
    #    mentioning NOSUPERUSER/NOBYPASSRLS in ALTER ROLE for non-superusers even when already false.
    bind.execute(
        sa.text(
            """
            DO $$
            DECLARE
              v_caller_super boolean;
              v_app record;
            BEGIN
              SELECT rolsuper INTO v_caller_super FROM pg_roles WHERE rolname = current_user;
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'loyalty_app') THEN
                IF v_caller_super THEN
                  CREATE ROLE loyalty_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
                ELSE
                  CREATE ROLE loyalty_app NOLOGIN NOCREATEDB NOCREATEROLE NOINHERIT;
                END IF;
              ELSE
                SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolinherit
                  INTO v_app
                  FROM pg_roles
                  WHERE rolname = 'loyalty_app';
                IF v_caller_super THEN
                  ALTER ROLE loyalty_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
                ELSE
                  IF v_app.rolsuper OR v_app.rolbypassrls THEN
                    RAISE EXCEPTION 'loyalty_app must not be superuser or have BYPASSRLS (rolsuper=%, rolbypassrls=%)',
                      v_app.rolsuper, v_app.rolbypassrls;
                  END IF;
                  IF v_app.rolcreatedb OR v_app.rolcreaterole OR v_app.rolinherit THEN
                    ALTER ROLE loyalty_app NOCREATEDB NOCREATEROLE NOINHERIT;
                  END IF;
                END IF;
              END IF;
            END $$;
            """
        )
    )

    # 2. Safe UUID GUC helpers (never raise on empty/invalid value, fail closed to NULL).
    bind.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION app_current_salon_id()
            RETURNS uuid
            LANGUAGE sql STABLE AS $$
              SELECT CASE
                WHEN current_setting('app.salon_id', true) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                THEN current_setting('app.salon_id', true)::uuid
                ELSE NULL
              END;
            $$;

            CREATE OR REPLACE FUNCTION app_current_account_id()
            RETURNS uuid
            LANGUAGE sql STABLE AS $$
              SELECT CASE
                WHEN current_setting('app.account_id', true) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                THEN current_setting('app.account_id', true)::uuid
                ELSE NULL
              END;
            $$;
            """
        )
    )

    # 3. Enable & FORCE Row-Level Security on salons and every table with salon_id.
    #    NO app.mode bypass!
    bind.execute(sa.text("ALTER TABLE salons ENABLE ROW LEVEL SECURITY"))
    bind.execute(sa.text("ALTER TABLE salons FORCE ROW LEVEL SECURITY"))
    bind.execute(sa.text("DROP POLICY IF EXISTS rls_salons_tenant ON salons"))
    bind.execute(
        sa.text(
            """
            CREATE POLICY rls_salons_tenant ON salons
              USING (id = app_current_salon_id())
              WITH CHECK (id = app_current_salon_id());
            """
        )
    )

    for tbl in SALON_SCOPED_TABLES:
        policy = f"rls_{tbl}_tenant"
        bind.execute(sa.text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))
        bind.execute(sa.text(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY"))
        bind.execute(sa.text(f"DROP POLICY IF EXISTS {policy} ON {tbl}"))
        bind.execute(
            sa.text(
                f"""
                CREATE POLICY {policy} ON {tbl}
                  USING (salon_id = app_current_salon_id())
                  WITH CHECK (salon_id = app_current_salon_id());
                """
            )
        )

    # If the migrator role itself is non-superuser (e.g. managed Postgres), allow only the owner role
    # (never loyalty_app, which is NOINHERIT and not a member) to operate inside SECURITY DEFINER helpers.
    row = bind.execute(
        sa.text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    ).one()
    owner_role, owner_super, owner_bypass = row[0], bool(row[1]), bool(row[2])
    if not owner_super and not owner_bypass:
        quoted_owner = bind.dialect.identifier_preparer.quote_identifier(owner_role)
        for tbl in DEFINER_TABLES:
            bind.execute(sa.text(f"DROP POLICY IF EXISTS rls_{tbl}_definer_owner ON {tbl}"))
            bind.execute(
                sa.text(
                    f"CREATE POLICY rls_{tbl}_definer_owner ON {tbl} "
                    f"FOR ALL TO {quoted_owner} USING (true) WITH CHECK (true)"
                )
            )

    # 4. Narrow SECURITY DEFINER functions (locked search_path = pg_catalog, public).
    bind.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION lf_salon_exists(p_salon_id uuid)
            RETURNS boolean
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT EXISTS (SELECT 1 FROM public.salons WHERE id = p_salon_id AND is_active = true);
            $$;

            CREATE OR REPLACE FUNCTION lf_list_active_salon_ids()
            RETURNS TABLE (salon_id uuid)
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT id FROM public.salons WHERE is_active = true ORDER BY created_at ASC;
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_default_salon_id()
            RETURNS uuid
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT COALESCE(
                (SELECT id FROM public.salons WHERE is_active = true AND name = 'Sharp Studio' ORDER BY created_at ASC LIMIT 1),
                (SELECT id FROM public.salons WHERE is_active = true ORDER BY created_at ASC LIMIT 1)
              );
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_staff_login(p_email text)
            RETURNS TABLE (
              staff_id uuid,
              salon_id uuid,
              role varchar,
              is_active boolean,
              password_hash varchar
            )
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT s.id, s.salon_id, s.role, s.is_active, c.password_hash
              FROM public.staff_credentials c
              JOIN public.staff s ON s.id = c.staff_id
              WHERE c.email = lower(btrim(p_email))
              LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_staff_by_id(p_staff_id uuid)
            RETURNS TABLE (
              id uuid,
              salon_id uuid,
              email varchar,
              full_name varchar,
              role varchar,
              is_active boolean
            )
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT s.id, s.salon_id, s.email, s.full_name, s.role, s.is_active
              FROM public.staff s
              WHERE s.id = p_staff_id
              LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION lf_insert_refresh_token(
              p_staff_id uuid,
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
              INSERT INTO public.refresh_tokens (
                id, staff_id, salon_id, jti, family_id, token_hash, expires_at, user_agent, ip_hash, created_at
              ) VALUES (
                v_id, p_staff_id, p_salon_id, p_jti, p_family_id, p_token_hash, p_expires_at, p_user_agent, p_ip_hash, p_created_at
              );
              RETURN v_id;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_staff_refresh(p_jti varchar)
            RETURNS TABLE (
              id uuid,
              staff_id uuid,
              salon_id uuid,
              family_id uuid,
              token_hash varchar,
              expires_at timestamptz,
              revoked_at timestamptz,
              replaced_by_jti varchar
            )
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            BEGIN
              RETURN QUERY
              SELECT r.id, r.staff_id, r.salon_id, r.family_id, r.token_hash, r.expires_at, r.revoked_at, r.replaced_by_jti
              FROM public.refresh_tokens r
              WHERE r.jti = p_jti
              LIMIT 1
              FOR UPDATE;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_rotate_or_revoke_staff_refresh(
              p_token_id uuid,
              p_family_id uuid,
              p_now timestamptz,
              p_replaced_by_jti varchar,
              p_revoke_family boolean
            )
            RETURNS void
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            BEGIN
              IF p_revoke_family THEN
                UPDATE public.refresh_tokens
                SET revoked_at = p_now
                WHERE family_id = p_family_id AND revoked_at IS NULL;
              ELSE
                UPDATE public.refresh_tokens
                SET revoked_at = p_now, replaced_by_jti = p_replaced_by_jti
                WHERE id = p_token_id;
              END IF;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_update_staff_password(
              p_staff_id uuid,
              p_password_hash varchar,
              p_now timestamptz
            )
            RETURNS void
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            BEGIN
              UPDATE public.staff_credentials
              SET password_hash = p_password_hash, password_changed_at = p_now, updated_at = p_now
              WHERE staff_id = p_staff_id;

              UPDATE public.refresh_tokens
              SET revoked_at = p_now
              WHERE staff_id = p_staff_id AND revoked_at IS NULL;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_insert_system_audit(
              p_actor_staff_id uuid,
              p_actor_type varchar,
              p_event_type varchar,
              p_entity_type varchar,
              p_entity_id uuid,
              p_request_id varchar,
              p_metadata jsonb
            )
            RETURNS void
            LANGUAGE sql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              INSERT INTO public.audit_logs (
                id, salon_id, actor_staff_id, actor_type, event_type, entity_type, entity_id, request_id, metadata_json, created_at
              ) VALUES (
                gen_random_uuid(), NULL, p_actor_staff_id, p_actor_type, p_event_type, p_entity_type, p_entity_id, p_request_id, COALESCE(p_metadata, '{}'::jsonb), now()
              );
            $$;

            CREATE OR REPLACE FUNCTION lf_create_salon(
              p_name varchar,
              p_timezone varchar,
              p_cooldown_hours integer
            )
            RETURNS uuid
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            DECLARE
              v_id uuid := gen_random_uuid();
            BEGIN
              INSERT INTO public.salons (
                id, name, timezone, cooldown_hours, geofence_radius_meters,
                birthday_emails_enabled, winback_emails_enabled, service_reminders_enabled, sms_reminders_enabled,
                winback_days, privacy_policy_version, is_active, daily_email_limit, created_at, updated_at
              ) VALUES (
                v_id, p_name, p_timezone, p_cooldown_hours, 100,
                true, true, true, false,
                45, '2026-01', true, 100, now(), now()
              );
              RETURN v_id;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_admin_list_salons(
              p_admin_id uuid,
              p_active_only boolean DEFAULT false
            )
            RETURNS TABLE (
              id uuid,
              name varchar,
              timezone varchar,
              is_active boolean,
              cooldown_hours integer,
              members bigint,
              staff_count bigint,
              created_at timestamptz
            )
            LANGUAGE plpgsql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            BEGIN
              IF NOT EXISTS (
                SELECT 1 FROM public.staff s
                WHERE s.id = p_admin_id AND s.role = 'platform_admin' AND s.is_active = true
              ) THEN
                RETURN;
              END IF;
              RETURN QUERY
              SELECT
                sal.id,
                sal.name,
                sal.timezone,
                sal.is_active,
                sal.cooldown_hours,
                (SELECT count(*) FROM public.customers c WHERE c.salon_id = sal.id),
                (SELECT count(*) FROM public.staff st WHERE st.salon_id = sal.id AND st.is_active = true),
                sal.created_at
              FROM public.salons sal
              WHERE (NOT p_active_only OR sal.is_active = true)
              ORDER BY CASE WHEN p_active_only THEN sal.name ELSE NULL END ASC,
                       CASE WHEN NOT p_active_only THEN sal.created_at ELSE NULL END DESC;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_customer_by_token_hash(p_token_hash varchar)
            RETURNS TABLE (
              customer_id uuid,
              salon_id uuid,
              member_code varchar,
              is_active boolean
            )
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT c.id, c.salon_id, c.member_code, c.is_active
              FROM public.customers c
              WHERE c.member_token_hash = p_token_hash AND c.is_active = true
              LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION lf_lookup_customer_refresh(p_jti varchar)
            RETURNS TABLE (
              id uuid,
              customer_id uuid,
              account_id uuid,
              salon_id uuid,
              family_id uuid,
              token_hash varchar,
              expires_at timestamptz,
              revoked_at timestamptz,
              replaced_by_jti varchar
            )
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            BEGIN
              RETURN QUERY
              SELECT r.id, r.customer_id, r.account_id, r.salon_id, r.family_id, r.token_hash, r.expires_at, r.revoked_at, r.replaced_by_jti
              FROM public.customer_refresh_tokens r
              WHERE r.jti = p_jti
              LIMIT 1
              FOR UPDATE;
            END;
            $$;

            CREATE OR REPLACE FUNCTION lf_member_code_exists(p_code varchar)
            RETURNS boolean
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT EXISTS (SELECT 1 FROM public.customers WHERE member_code = p_code);
            $$;

            CREATE OR REPLACE FUNCTION lf_referral_code_exists(p_code varchar)
            RETURNS boolean
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT EXISTS (SELECT 1 FROM public.customer_profiles WHERE referral_code = p_code);
            $$;

            CREATE OR REPLACE FUNCTION lf_find_salons_for_opt_out(p_email text, p_phone text)
            RETURNS TABLE (salon_id uuid)
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT DISTINCT cp.salon_id
              FROM public.customer_profiles cp
              WHERE (NULLIF(lower(btrim(p_email)), '') IS NOT NULL AND cp.email = lower(btrim(p_email)))
                 OR (NULLIF(btrim(p_phone), '') IS NOT NULL AND cp.phone = btrim(p_phone));
            $$;

            CREATE OR REPLACE FUNCTION lf_cleanup_null_idempotency_keys(p_now timestamptz)
            RETURNS integer
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
            DECLARE
              v_count integer;
            BEGIN
              DELETE FROM public.idempotency_keys WHERE salon_id IS NULL AND expires_at <= p_now;
              GET DIAGNOSTICS v_count = ROW_COUNT;
              RETURN v_count;
            END;
            $$;

            -- Bound strictly to app.account_id (verified session account); returns ONLY joined salons.
            CREATE OR REPLACE FUNCTION lf_my_salons()
            RETURNS TABLE (
              salon_id uuid,
              salon_name varchar,
              salon_timezone varchar,
              customer_id uuid,
              member_code varchar,
              stamps_balance integer,
              lifetime_stamps integer,
              loyalty_badge varchar
            )
            LANGUAGE sql STABLE SECURITY DEFINER
            SET search_path = pg_catalog, public AS $$
              SELECT s.id, s.name, s.timezone, c.id, c.member_code, c.stamps_balance, c.lifetime_stamps, c.loyalty_badge
              FROM public.customers c
              JOIN public.salons s ON s.id = c.salon_id
              WHERE app_current_account_id() IS NOT NULL
                AND c.account_id = app_current_account_id()
                AND c.is_active = true
                AND s.is_active = true
              ORDER BY c.updated_at DESC;
            $$;
            """
        )
    )

    # 5. Least-privilege grants for loyalty_app.
    bind.execute(sa.text("GRANT USAGE ON SCHEMA public TO loyalty_app"))
    bind.execute(sa.text("GRANT SELECT, UPDATE ON salons TO loyalty_app"))
    for tbl in SALON_SCOPED_TABLES:
        if tbl in APPEND_ONLY_TABLES:
            bind.execute(sa.text(f"GRANT SELECT, INSERT ON {tbl} TO loyalty_app"))
        else:
            bind.execute(sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tbl} TO loyalty_app"))
    for tbl in GLOBAL_TABLES_RW:
        bind.execute(sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tbl} TO loyalty_app"))
    bind.execute(sa.text("GRANT SELECT ON alembic_version TO loyalty_app"))

    for fn in HELPER_FUNCTIONS:
        bind.execute(sa.text(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC"))
        bind.execute(sa.text(f"GRANT EXECUTE ON FUNCTION {fn} TO loyalty_app"))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Revoke grants if loyalty_app exists.
    bind.execute(
        sa.text(
            """
            DO $$
            BEGIN
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'loyalty_app') THEN
                REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM loyalty_app;
                REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public FROM loyalty_app;
                REVOKE USAGE ON SCHEMA public FROM loyalty_app;
              END IF;
            END $$;
            """
        )
    )

    for tbl in DEFINER_TABLES:
        bind.execute(sa.text(f"DROP POLICY IF EXISTS rls_{tbl}_definer_owner ON {tbl}"))

    for tbl in SALON_SCOPED_TABLES:
        bind.execute(sa.text(f"DROP POLICY IF EXISTS rls_{tbl}_tenant ON {tbl}"))
        bind.execute(sa.text(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY"))
        bind.execute(sa.text(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY"))

    bind.execute(sa.text("DROP POLICY IF EXISTS rls_salons_tenant ON salons"))
    bind.execute(sa.text("ALTER TABLE salons NO FORCE ROW LEVEL SECURITY"))
    bind.execute(sa.text("ALTER TABLE salons DISABLE ROW LEVEL SECURITY"))

    for fn in reversed(HELPER_FUNCTIONS):
        bind.execute(sa.text(f"DROP FUNCTION IF EXISTS {fn}"))
