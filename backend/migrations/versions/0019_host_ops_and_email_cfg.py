"""Add host-only platform_settings (email provider config + retention + backup status), message claim lease, and host ops RPCs.

Revision ID: 0019_host_ops_and_email_cfg
Revises: 0018_quotas_and_scale_indexes
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = "0019_host_ops_and_email_cfg"
down_revision = "0018_quotas_and_scale_indexes"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    stmts = [
        # ---- Host-only singleton platform_settings (NO API keys or secrets stored in DB!) ----
        """
        CREATE TABLE IF NOT EXISTS platform_settings (
            id VARCHAR(16) PRIMARY KEY CHECK (id = 'global'),
            email_provider VARCHAR(16) NOT NULL DEFAULT '' CHECK (email_provider IN ('', 'brevo', 'ses', 'smtp')),
            email_from VARCHAR(255) NOT NULL DEFAULT '',
            email_from_name VARCHAR(120) NOT NULL DEFAULT 'LoyaltyFlow',
            ses_region VARCHAR(32) NOT NULL DEFAULT 'ap-south-1',
            email_test_ok_at TIMESTAMPTZ NULL,
            email_test_provider VARCHAR(16) NULL,
            email_test_sender VARCHAR(255) NULL,
            email_test_recipient_masked VARCHAR(160) NULL,
            audit_retention_days INTEGER NOT NULL DEFAULT 365 CHECK (audit_retention_days >= 30 AND audit_retention_days <= 3650),
            last_backup_at TIMESTAMPTZ NULL,
            last_backup_status VARCHAR(32) NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        INSERT INTO platform_settings (id) VALUES ('global') ON CONFLICT (id) DO NOTHING
        """,
        """
        ALTER TABLE platform_settings ENABLE ROW LEVEL SECURITY
        """,
        """
        ALTER TABLE platform_settings FORCE ROW LEVEL SECURITY
        """,
        """
        REVOKE ALL ON TABLE platform_settings FROM loyalty_app
        """,
        # ---- Atomic claim lease for queued messages (prevents double-send or loss across provider switches) ----
        """
        ALTER TABLE messages
            ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ NULL
        """,
        """
        ALTER TABLE messages DROP CONSTRAINT IF EXISTS ck_messages_status
        """,
        """
        ALTER TABLE messages
            ADD CONSTRAINT ck_messages_status
            CHECK (status IN ('queued', 'sending', 'sent', 'suppressed', 'failed'))
        """,
        # ---- Index for fast per-salon audit log filtering & CSV export ----
        """
        CREATE INDEX IF NOT EXISTS ix_audit_logs_salon_created_event
            ON audit_logs (salon_id, created_at DESC, event_type)
        """,
        # ---- Narrow runtime helper (non-secret active email config only) ----
        """
        CREATE OR REPLACE FUNCTION lf_get_runtime_email_config()
        RETURNS TABLE (
            email_provider varchar,
            email_from varchar,
            email_from_name varchar,
            ses_region varchar,
            audit_retention_days integer
        )
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            SELECT p.email_provider, p.email_from, p.email_from_name, p.ses_region, p.audit_retention_days
            FROM public.platform_settings p
            WHERE p.id = 'global'
            LIMIT 1;
        $$;
        """,
        # ---- Host-session-checked platform settings RPCs ----
        """
        CREATE OR REPLACE FUNCTION lf_host_get_platform_settings(p_session_id uuid, p_now timestamptz)
        RETURNS TABLE (
            email_provider varchar,
            email_from varchar,
            email_from_name varchar,
            ses_region varchar,
            email_test_ok_at timestamptz,
            email_test_provider varchar,
            email_test_sender varchar,
            email_test_recipient_masked varchar,
            audit_retention_days integer,
            last_backup_at timestamptz,
            last_backup_status varchar,
            updated_at timestamptz
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT p.email_provider, p.email_from, p.email_from_name, p.ses_region,
                   p.email_test_ok_at, p.email_test_provider, p.email_test_sender,
                   p.email_test_recipient_masked, p.audit_retention_days,
                   p.last_backup_at, p.last_backup_status, p.updated_at
            FROM public.platform_settings p WHERE p.id = 'global';
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_record_email_test(
            p_session_id uuid,
            p_provider text,
            p_sender text,
            p_recipient_masked text,
            p_now timestamptz
        )
        RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN false; END IF;
            INSERT INTO public.platform_settings (id) VALUES ('global') ON CONFLICT (id) DO NOTHING;
            UPDATE public.platform_settings
               SET email_test_ok_at = p_now,
                   email_test_provider = left(lower(p_provider), 16),
                   email_test_sender = left(lower(p_sender), 255),
                   email_test_recipient_masked = left(p_recipient_masked, 160),
                   updated_at = p_now
             WHERE id = 'global';
            RETURN true;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_switch_email_provider(
            p_session_id uuid,
            p_provider text,
            p_sender text,
            p_from_name text,
            p_ses_region text,
            p_now timestamptz
        )
        RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_ps public.platform_settings%ROWTYPE;
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN 'unauthorized'; END IF;
            SELECT * INTO v_ps FROM public.platform_settings WHERE id = 'global' FOR UPDATE;
            IF v_ps.email_test_ok_at IS NULL
               OR lower(COALESCE(v_ps.email_test_provider, '')) <> lower(p_provider)
               OR lower(COALESCE(v_ps.email_test_sender, '')) <> lower(p_sender)
               OR v_ps.email_test_ok_at < (p_now - interval '24 hours') THEN
                RETURN 'test_required';
            END IF;
            UPDATE public.platform_settings
               SET email_provider = lower(left(p_provider, 16)),
                   email_from = lower(left(p_sender, 255)),
                   email_from_name = left(COALESCE(NULLIF(trim(p_from_name), ''), 'LoyaltyFlow'), 120),
                   ses_region = left(COALESCE(NULLIF(trim(p_ses_region), ''), 'ap-south-1'), 32),
                   updated_at = p_now
             WHERE id = 'global';
            RETURN 'ok';
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_update_retention(p_session_id uuid, p_days integer, p_now timestamptz)
        RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN NULL; END IF;
            IF p_days < 30 OR p_days > 3650 THEN RAISE EXCEPTION 'Retention days must be between 30 and 3650'; END IF;
            UPDATE public.platform_settings SET audit_retention_days = p_days, updated_at = p_now WHERE id = 'global';
            RETURN p_days;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_system_stats(p_session_id uuid, p_now timestamptz)
        RETURNS TABLE (
            alembic_version varchar,
            salons_total integer,
            salons_active integer,
            queued_messages integer,
            sending_messages integer,
            failed_messages integer,
            sent_today_email integer,
            sent_today_sms integer,
            email_daily_cap integer,
            sms_daily_cap integer
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_today date;
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            v_today := (p_now AT TIME ZONE 'UTC')::date;
            RETURN QUERY
            SELECT
                COALESCE((SELECT a.version_num FROM public.alembic_version a LIMIT 1), 'unknown')::varchar,
                (SELECT count(*)::integer FROM public.salons),
                (SELECT count(*)::integer FROM public.salons WHERE is_active),
                (SELECT count(*)::integer FROM public.messages WHERE status = 'queued'),
                (SELECT count(*)::integer FROM public.messages WHERE status = 'sending'),
                (SELECT count(*)::integer FROM public.messages WHERE status = 'failed'),
                COALESCE((SELECT e.transactional_sent + e.marketing_sent FROM public.email_quota_usage e WHERE e.usage_date = v_today), 0)::integer,
                COALESCE((SELECT sq.transactional_sent + sq.marketing_sent FROM public.sms_quota_usage sq WHERE sq.usage_date = v_today), 0)::integer,
                COALESCE((SELECT e.daily_cap FROM public.email_quota_usage e WHERE e.usage_date = v_today), 0)::integer,
                COALESCE((SELECT sq.daily_cap FROM public.sms_quota_usage sq WHERE sq.usage_date = v_today), 0)::integer;
        END;
        $$;
        """,
        # ---- Cross-salon host management RPCs (never expose passwords, OTP codes, or tokens!) ----
        """
        CREATE OR REPLACE FUNCTION lf_host_set_salon_active(p_session_id uuid, p_salon_id uuid, p_is_active boolean, p_now timestamptz)
        RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN false; END IF;
            UPDATE public.salons SET is_active = p_is_active, updated_at = p_now WHERE id = p_salon_id;
            RETURN FOUND;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_owners(p_session_id uuid, p_salon_id uuid, p_now timestamptz)
        RETURNS TABLE (id uuid, email varchar, full_name varchar, role varchar, is_active boolean, created_at timestamptz)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT s.id, s.email, s.full_name, s.role, s.is_active, s.created_at
            FROM public.staff s WHERE s.salon_id = p_salon_id ORDER BY s.created_at ASC;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_set_owner_active(p_session_id uuid, p_salon_id uuid, p_staff_id uuid, p_is_active boolean, p_now timestamptz)
        RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN false; END IF;
            UPDATE public.staff SET is_active = p_is_active, updated_at = p_now
             WHERE id = p_staff_id AND salon_id = p_salon_id AND role <> 'platform_admin';
            IF NOT FOUND THEN RETURN false; END IF;
            IF NOT p_is_active THEN
                UPDATE public.refresh_tokens SET revoked_at = p_now WHERE staff_id = p_staff_id AND revoked_at IS NULL;
            END IF;
            RETURN true;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_customers(p_session_id uuid, p_salon_id uuid, p_limit integer, p_now timestamptz)
        RETURNS TABLE (
            id uuid, member_code varchar, display_name varchar, email varchar, phone varchar,
            stamps_balance integer, lifetime_stamps integer, loyalty_badge varchar,
            marketing_ok boolean, sms_ok boolean, is_active boolean, created_at timestamptz
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT c.id, c.member_code, c.display_name, p.email, p.phone,
                   c.stamps_balance, c.lifetime_stamps, c.loyalty_badge,
                   COALESCE(p.marketing_ok AND p.opted_out_at IS NULL, false),
                   COALESCE(p.sms_ok AND p.opted_out_at IS NULL, false),
                   c.is_active, c.created_at
            FROM public.customers c
            LEFT JOIN public.customer_profiles p ON p.customer_id = c.id
            WHERE c.salon_id = p_salon_id
            ORDER BY c.created_at DESC
            LIMIT LEAST(GREATEST(p_limit, 1), 500);
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_set_customer_active(p_session_id uuid, p_salon_id uuid, p_customer_id uuid, p_is_active boolean, p_now timestamptz)
        RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN false; END IF;
            UPDATE public.customers SET is_active = p_is_active, updated_at = p_now
             WHERE id = p_customer_id AND salon_id = p_salon_id;
            RETURN FOUND;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_visits(p_session_id uuid, p_salon_id uuid, p_limit integer, p_now timestamptz)
        RETURNS TABLE (
            id uuid, customer_name varchar, member_code varchar, status varchar,
            details_status varchar, stamped_at timestamptz, void_reason varchar,
            services_summary text, listed_value_minor integer
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT v.id, c.display_name, c.member_code, v.status, v.details_status, v.stamped_at, v.void_reason,
                   COALESCE((SELECT string_agg(vs.service_name_snapshot || ' (' || vs.staff_name_snapshot || ')', ', ' ORDER BY vs.sort_order)
                             FROM public.visit_services vs WHERE vs.visit_id = v.id), ''),
                   COALESCE((SELECT sum(vs.price_minor_snapshot)::integer
                             FROM public.visit_services vs WHERE vs.visit_id = v.id), 0)
            FROM public.visits v
            JOIN public.customers c ON c.id = v.customer_id
            WHERE v.salon_id = p_salon_id
            ORDER BY v.stamped_at DESC
            LIMIT LEAST(GREATEST(p_limit, 1), 300);
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_service_staff(p_session_id uuid, p_salon_id uuid, p_now timestamptz)
        RETURNS TABLE (id uuid, name varchar, phone varchar, is_active boolean, created_at timestamptz)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT s.id, s.name, s.phone, s.is_active, s.created_at
            FROM public.service_staff s WHERE s.salon_id = p_salon_id
            ORDER BY s.is_active DESC, s.name ASC;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_set_service_staff_active(p_session_id uuid, p_salon_id uuid, p_staff_id uuid, p_is_active boolean, p_now timestamptz)
        RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN false; END IF;
            UPDATE public.service_staff SET is_active = p_is_active, updated_at = p_now
             WHERE id = p_staff_id AND salon_id = p_salon_id;
            RETURN FOUND;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_rewards(p_session_id uuid, p_salon_id uuid, p_limit integer, p_now timestamptz)
        RETURNS TABLE (id uuid, customer_name varchar, reward_name varchar, redemption_code varchar, status varchar, source_type varchar, expires_at timestamptz, redeemed_at timestamptz, created_at timestamptz)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT r.id, c.display_name, r.reward_name, r.redemption_code, r.status, r.source_type, r.expires_at, r.redeemed_at, r.created_at
            FROM public.rewards r
            JOIN public.customers c ON c.id = r.customer_id
            WHERE r.salon_id = p_salon_id
            ORDER BY r.created_at DESC
            LIMIT LEAST(GREATEST(p_limit, 1), 300);
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_referrals(p_session_id uuid, p_salon_id uuid, p_limit integer, p_now timestamptz)
        RETURNS TABLE (id uuid, referrer_name varchar, referred_name varchar, bonus_stamps integer, status varchar, awarded_at timestamptz, reversed_at timestamptz, reversal_reason varchar)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT ra.id, c1.display_name, c2.display_name, ra.bonus_stamps, ra.status, ra.awarded_at, ra.reversed_at, ra.reversal_reason
            FROM public.referral_awards ra
            JOIN public.customers c1 ON c1.id = ra.referrer_customer_id
            JOIN public.customers c2 ON c2.id = ra.referred_customer_id
            WHERE ra.salon_id = p_salon_id
            ORDER BY ra.awarded_at DESC
            LIMIT LEAST(GREATEST(p_limit, 1), 300);
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_email_usage(p_session_id uuid, p_salon_id uuid, p_now timestamptz)
        RETURNS TABLE (channel varchar, status varchar, count integer)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT m.channel, m.status, count(*)::integer
            FROM public.messages m WHERE m.salon_id = p_salon_id
            GROUP BY m.channel, m.status
            ORDER BY m.channel, m.status;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_salon_audit_logs(
            p_session_id uuid,
            p_salon_id uuid,
            p_from timestamptz,
            p_to timestamptz,
            p_event_type text,
            p_limit integer,
            p_now timestamptz
        )
        RETURNS TABLE (
            id uuid,
            salon_id uuid,
            actor_staff_id uuid,
            actor_type varchar,
            event_type varchar,
            entity_type varchar,
            entity_id uuid,
            metadata_json jsonb,
            created_at timestamptz
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            RETURN QUERY
            SELECT a.id, a.salon_id, a.actor_staff_id, a.actor_type, a.event_type,
                   a.entity_type, a.entity_id, a.metadata_json, a.created_at
            FROM public.audit_logs a
            WHERE (p_salon_id IS NULL OR a.salon_id = p_salon_id)
              AND (p_from IS NULL OR a.created_at >= p_from)
              AND (p_to IS NULL OR a.created_at < p_to)
              AND (p_event_type IS NULL OR p_event_type = '' OR a.event_type ILIKE '%' || p_event_type || '%')
            ORDER BY a.created_at DESC
            LIMIT LEAST(GREATEST(p_limit, 1), 5000);
        END;
        $$;
        """,
    ]

    for fn in (
        "lf_get_runtime_email_config()",
        "lf_host_get_platform_settings(uuid, timestamptz)",
        "lf_host_record_email_test(uuid, text, text, text, timestamptz)",
        "lf_host_switch_email_provider(uuid, text, text, text, text, timestamptz)",
        "lf_host_update_retention(uuid, integer, timestamptz)",
        "lf_host_system_stats(uuid, timestamptz)",
        "lf_host_set_salon_active(uuid, uuid, boolean, timestamptz)",
        "lf_host_list_owners(uuid, uuid, timestamptz)",
        "lf_host_set_owner_active(uuid, uuid, uuid, boolean, timestamptz)",
        "lf_host_list_customers(uuid, uuid, integer, timestamptz)",
        "lf_host_set_customer_active(uuid, uuid, uuid, boolean, timestamptz)",
        "lf_host_list_visits(uuid, uuid, integer, timestamptz)",
        "lf_host_list_service_staff(uuid, uuid, timestamptz)",
        "lf_host_set_service_staff_active(uuid, uuid, uuid, boolean, timestamptz)",
        "lf_host_list_rewards(uuid, uuid, integer, timestamptz)",
        "lf_host_list_referrals(uuid, uuid, integer, timestamptz)",
        "lf_host_email_usage(uuid, uuid, timestamptz)",
        "lf_host_salon_audit_logs(uuid, uuid, timestamptz, timestamptz, text, integer, timestamptz)",
    ):
        stmts.append(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        stmts.append(f"GRANT EXECUTE ON FUNCTION {fn} TO loyalty_app")

    for stmt in stmts:
        bind.execute(sa.text(stmt))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    for fn in (
        "lf_host_salon_audit_logs(uuid, uuid, timestamptz, timestamptz, text, integer, timestamptz)",
        "lf_host_email_usage(uuid, uuid, timestamptz)",
        "lf_host_list_referrals(uuid, uuid, integer, timestamptz)",
        "lf_host_list_rewards(uuid, uuid, integer, timestamptz)",
        "lf_host_set_service_staff_active(uuid, uuid, uuid, boolean, timestamptz)",
        "lf_host_list_service_staff(uuid, uuid, timestamptz)",
        "lf_host_list_visits(uuid, uuid, integer, timestamptz)",
        "lf_host_set_customer_active(uuid, uuid, uuid, boolean, timestamptz)",
        "lf_host_list_customers(uuid, uuid, integer, timestamptz)",
        "lf_host_set_owner_active(uuid, uuid, uuid, boolean, timestamptz)",
        "lf_host_list_owners(uuid, uuid, timestamptz)",
        "lf_host_set_salon_active(uuid, uuid, boolean, timestamptz)",
        "lf_host_system_stats(uuid, timestamptz)",
        "lf_host_update_retention(uuid, integer, timestamptz)",
        "lf_host_switch_email_provider(uuid, text, text, text, text, timestamptz)",
        "lf_host_record_email_test(uuid, text, text, text, timestamptz)",
        "lf_host_get_platform_settings(uuid, timestamptz)",
        "lf_get_runtime_email_config()",
    ):
        bind.execute(sa.text(f"DROP FUNCTION IF EXISTS {fn}"))

    for stmt in (
        "DROP INDEX IF EXISTS ix_audit_logs_salon_created_event",
        "ALTER TABLE messages DROP COLUMN IF EXISTS claimed_at",
        "DROP TABLE IF EXISTS platform_settings",
    ):
        bind.execute(sa.text(stmt))
