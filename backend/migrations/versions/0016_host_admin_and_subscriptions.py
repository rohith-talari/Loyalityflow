"""Add isolated singleton host admin (2FA, recovery codes, short sessions, audit) and Razorpay salon subscriptions.

Revision ID: 0016_host_admin_subscriptions
Revises: 0015_salon_registry_csv
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0016_host_admin_subscriptions"
down_revision = "0015_salon_registry_csv"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if not is_pg:
        # SQLite unit tests rely on db.create_all() using models.py directly.
        return

    stmts = [
        # ---- Host-only tables (NO permissive RLS policy + REVOKE ALL from loyalty_app) ----
        """
        CREATE TABLE IF NOT EXISTS host_admins (
            id VARCHAR(16) PRIMARY KEY CHECK (id = 'host'),
            email VARCHAR(255) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            totp_secret_enc TEXT NULL,
            totp_enabled_at TIMESTAMPTZ NULL,
            last_totp_step INTEGER NULL,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS host_admin_recovery_codes (
            id UUID PRIMARY KEY,
            code_hash VARCHAR(64) NOT NULL UNIQUE,
            used_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS host_admin_sessions (
            id UUID PRIMARY KEY,
            jti VARCHAR(64) NOT NULL UNIQUE,
            refresh_hash VARCHAR(64) NOT NULL UNIQUE,
            expires_at TIMESTAMPTZ NOT NULL,
            revoked_at TIMESTAMPTZ NULL,
            ip_hash VARCHAR(64) NULL,
            user_agent VARCHAR(255) NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_host_admin_sessions_expires_at ON host_admin_sessions (expires_at)",
        """
        CREATE TABLE IF NOT EXISTS host_admin_audit_logs (
            id UUID PRIMARY KEY,
            action VARCHAR(80) NOT NULL,
            target_salon_id UUID NULL,
            metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            ip_hash VARCHAR(64) NULL,
            user_agent VARCHAR(255) NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_host_admin_audit_logs_action ON host_admin_audit_logs (action)",
        "CREATE INDEX IF NOT EXISTS ix_host_admin_audit_logs_target_salon_id ON host_admin_audit_logs (target_salon_id)",
        "CREATE INDEX IF NOT EXISTS ix_host_admin_audit_logs_created_at ON host_admin_audit_logs (created_at)",
        """
        CREATE TABLE IF NOT EXISTS razorpay_webhook_events (
            id UUID PRIMARY KEY,
            event_id VARCHAR(120) NOT NULL UNIQUE,
            event_type VARCHAR(80) NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'processing' CHECK (status IN ('processing','processed','ignored','failed')),
            payload_summary_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            processed_at TIMESTAMPTZ NULL
        )
        """,
        # ---- Tenant-scoped subscription tables (ENABLE + FORCE RLS) ----
        """
        CREATE TABLE IF NOT EXISTS salon_subscriptions (
            salon_id UUID PRIMARY KEY REFERENCES salons(id) ON DELETE CASCADE,
            plan VARCHAR(16) NOT NULL DEFAULT 'free' CHECK (plan IN ('free','premium')),
            status VARCHAR(16) NOT NULL DEFAULT 'free' CHECK (status IN ('free','active','expired','revoked')),
            starts_at TIMESTAMPTZ NULL,
            expires_at TIMESTAMPTZ NULL,
            revoked_at TIMESTAMPTZ NULL,
            revoke_reason VARCHAR(300) NULL,
            updated_by_host_at TIMESTAMPTZ NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_salon_subscriptions_expires_at ON salon_subscriptions (expires_at)",
        """
        CREATE TABLE IF NOT EXISTS subscription_payments (
            id UUID PRIMARY KEY,
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            razorpay_order_id VARCHAR(80) NOT NULL UNIQUE,
            razorpay_payment_id VARCHAR(80) NULL UNIQUE,
            razorpay_refund_id VARCHAR(80) NULL UNIQUE,
            amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
            currency VARCHAR(8) NOT NULL DEFAULT 'INR',
            period_days INTEGER NOT NULL DEFAULT 30 CHECK (period_days >= 1),
            status VARCHAR(16) NOT NULL DEFAULT 'created' CHECK (status IN ('created','captured','failed','refunded')),
            needs_review BOOLEAN NOT NULL DEFAULT FALSE,
            error_code VARCHAR(80) NULL,
            captured_at TIMESTAMPTZ NULL,
            refunded_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_subscription_payments_salon_id ON subscription_payments (salon_id)",
        "CREATE INDEX IF NOT EXISTS ix_subscription_payments_created_at ON subscription_payments (created_at)",
        """
        CREATE TABLE IF NOT EXISTS subscription_events (
            id UUID PRIMARY KEY,
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            event_type VARCHAR(40) NOT NULL,
            actor_type VARCHAR(24) NOT NULL,
            reason VARCHAR(300) NULL,
            metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_subscription_events_salon_id ON subscription_events (salon_id)",
        "CREATE INDEX IF NOT EXISTS ix_subscription_events_created_at ON subscription_events (created_at)",
        # ---- RLS lockdown on ALL new tables ----
        "ALTER TABLE host_admins ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE host_admins FORCE ROW LEVEL SECURITY",
        "ALTER TABLE host_admin_recovery_codes ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE host_admin_recovery_codes FORCE ROW LEVEL SECURITY",
        "ALTER TABLE host_admin_sessions ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE host_admin_sessions FORCE ROW LEVEL SECURITY",
        "ALTER TABLE host_admin_audit_logs ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE host_admin_audit_logs FORCE ROW LEVEL SECURITY",
        "ALTER TABLE razorpay_webhook_events ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE razorpay_webhook_events FORCE ROW LEVEL SECURITY",
        "ALTER TABLE salon_subscriptions ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE salon_subscriptions FORCE ROW LEVEL SECURITY",
        "DROP POLICY IF EXISTS rls_salon_subscriptions_tenant ON salon_subscriptions",
        "CREATE POLICY rls_salon_subscriptions_tenant ON salon_subscriptions USING (salon_id = app_current_salon_id()) WITH CHECK (salon_id = app_current_salon_id())",
        "ALTER TABLE subscription_payments ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE subscription_payments FORCE ROW LEVEL SECURITY",
        "DROP POLICY IF EXISTS rls_subscription_payments_tenant ON subscription_payments",
        "CREATE POLICY rls_subscription_payments_tenant ON subscription_payments USING (salon_id = app_current_salon_id()) WITH CHECK (salon_id = app_current_salon_id())",
        "ALTER TABLE subscription_events ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE subscription_events FORCE ROW LEVEL SECURITY",
        "DROP POLICY IF EXISTS rls_subscription_events_tenant ON subscription_events",
        "CREATE POLICY rls_subscription_events_tenant ON subscription_events USING (salon_id = app_current_salon_id()) WITH CHECK (salon_id = app_current_salon_id())",
        # ---- Backfill existing salons with 30 days of Premium ----
        """
        INSERT INTO salon_subscriptions (salon_id, plan, status, starts_at, expires_at, updated_at)
        SELECT s.id, 'premium', 'active', now(), now() + interval '30 days', now()
        FROM salons s
        ON CONFLICT (salon_id) DO NOTHING
        """,
        """
        INSERT INTO subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
        SELECT gen_random_uuid(), s.id, 'initial_30d_grant', 'migration', 'Existing salon granted 30 days of Premium', '{}'::jsonb, now()
        FROM salons s
        WHERE NOT EXISTS (
            SELECT 1 FROM subscription_events e WHERE e.salon_id = s.id AND e.event_type = 'initial_30d_grant'
        )
        """,
        # ---- Narrow SECURITY DEFINER helpers (NO app.mode bypass; session-checked) ----
        """
        CREATE OR REPLACE FUNCTION lf_host_create_singleton(p_email text, p_pw_hash text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          INSERT INTO public.host_admins (id, email, password_hash, created_at, updated_at)
          VALUES ('host', lower(trim(p_email)), p_pw_hash, now(), now());
          INSERT INTO public.host_admin_audit_logs (id, action, metadata_json, created_at)
          VALUES (gen_random_uuid(), 'host.created_cli', jsonb_build_object('email', lower(trim(p_email))), now());
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_reset_2fa(p_now timestamptz)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          UPDATE public.host_admins
          SET totp_secret_enc = NULL, totp_enabled_at = NULL, last_totp_step = NULL,
              failed_attempts = 0, locked_until = NULL, updated_at = p_now
          WHERE id = 'host';
          DELETE FROM public.host_admin_recovery_codes;
          UPDATE public.host_admin_sessions SET revoked_at = p_now WHERE revoked_at IS NULL;
          INSERT INTO public.host_admin_audit_logs (id, action, metadata_json, created_at)
          VALUES (gen_random_uuid(), 'host.2fa_reset_cli', '{}'::jsonb, p_now);
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_get()
        RETURNS TABLE (
          id varchar, email varchar, password_hash varchar, totp_secret_enc text,
          totp_enabled_at timestamptz, last_totp_step integer,
          failed_attempts integer, locked_until timestamptz
        ) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT id, email, password_hash, totp_secret_enc, totp_enabled_at, last_totp_step, failed_attempts, locked_until
          FROM public.host_admins WHERE id = 'host';
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_set_lock(p_fa integer, p_lu timestamptz)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          UPDATE public.host_admins SET failed_attempts = p_fa, locked_until = p_lu, updated_at = now() WHERE id = 'host';
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_save_totp(p_sec text, p_en timestamptz, p_step integer)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          UPDATE public.host_admins
          SET totp_secret_enc = COALESCE(p_sec, totp_secret_enc),
              totp_enabled_at = COALESCE(p_en, totp_enabled_at),
              last_totp_step = COALESCE(p_step, last_totp_step),
              updated_at = now()
          WHERE id = 'host';
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_replace_recovery_codes(p_hashes text[], p_now timestamptz)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_h text;
        BEGIN
          DELETE FROM public.host_admin_recovery_codes;
          FOREACH v_h IN ARRAY p_hashes LOOP
            INSERT INTO public.host_admin_recovery_codes (id, code_hash, created_at)
            VALUES (gen_random_uuid(), v_h, p_now);
          END LOOP;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_consume_recovery_code(p_hash text, p_now timestamptz)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_cnt integer;
        BEGIN
          UPDATE public.host_admin_recovery_codes SET used_at = p_now
          WHERE code_hash = p_hash AND used_at IS NULL;
          GET DIAGNOSTICS v_cnt = ROW_COUNT;
          RETURN v_cnt > 0;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_create_session(p_sid uuid, p_jti text, p_rhash text, p_exp timestamptz, p_iph text, p_ua text, p_now timestamptz)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          IF EXISTS (SELECT 1 FROM public.host_admin_sessions WHERE id = p_sid) THEN
            UPDATE public.host_admin_sessions SET revoked_at = p_now WHERE id = p_sid;
            INSERT INTO public.host_admin_sessions (id, jti, refresh_hash, expires_at, ip_hash, user_agent, created_at)
            VALUES (gen_random_uuid(), p_jti, p_rhash, p_exp, p_iph, p_ua, p_now);
          ELSE
            INSERT INTO public.host_admin_sessions (id, jti, refresh_hash, expires_at, ip_hash, user_agent, created_at)
            VALUES (p_sid, p_jti, p_rhash, p_exp, p_iph, p_ua, p_now);
          END IF;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_session_active(p_sid uuid, p_now timestamptz)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT EXISTS (
            SELECT 1 FROM public.host_admin_sessions
            WHERE id = p_sid AND revoked_at IS NULL AND expires_at > p_now
          );
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_find_refresh(p_rhash text)
        RETURNS TABLE (id uuid, expires_at timestamptz, revoked_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT id, expires_at, revoked_at FROM public.host_admin_sessions WHERE refresh_hash = p_rhash;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_revoke_refresh(p_rhash text, p_now timestamptz)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          UPDATE public.host_admin_sessions SET revoked_at = p_now WHERE refresh_hash = p_rhash AND revoked_at IS NULL;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_audit(p_act text, p_sid text, p_meta jsonb, p_iph text, p_ua text, p_now timestamptz)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          INSERT INTO public.host_admin_audit_logs (id, action, target_salon_id, metadata_json, ip_hash, user_agent, created_at)
          VALUES (gen_random_uuid(), left(p_act, 80), CASE WHEN p_sid IS NULL OR p_sid = '' THEN NULL ELSE p_sid::uuid END, COALESCE(p_meta, '{}'::jsonb), p_iph, left(p_ua, 255), p_now);
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_salons(p_session_id uuid, p_now timestamptz)
        RETURNS TABLE (
          id uuid, name varchar, address text, salon_email varchar, owner_email varchar, owner_name varchar,
          timezone varchar, is_active boolean, email_verified boolean, members bigint, created_at timestamptz,
          plan varchar, raw_status varchar, starts_at timestamptz, expires_at timestamptz,
          revoked_at timestamptz, revoke_reason varchar, paid_total_paise bigint, paid_count bigint, needs_review_count bigint
        ) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
          RETURN QUERY
          SELECT
            sal.id, sal.name, sal.address, sal.email, ow.email, ow.full_name, sal.timezone,
            sal.is_active, (sal.email_verified_at IS NOT NULL),
            (SELECT count(*) FROM public.customers c WHERE c.salon_id = sal.id),
            sal.created_at,
            COALESCE(sub.plan, 'free'), COALESCE(sub.status, 'free'), sub.starts_at, sub.expires_at,
            sub.revoked_at, sub.revoke_reason,
            COALESCE((SELECT sum(p.amount_paise)::bigint FROM public.subscription_payments p WHERE p.salon_id = sal.id AND p.status = 'captured'), 0),
            (SELECT count(*) FROM public.subscription_payments p WHERE p.salon_id = sal.id AND p.status = 'captured'),
            (SELECT count(*) FROM public.subscription_payments p WHERE p.salon_id = sal.id AND p.needs_review = true)
          FROM public.salons sal
          LEFT JOIN public.salon_subscriptions sub ON sub.salon_id = sal.id
          LEFT JOIN LATERAL (
            SELECT st.email, st.full_name FROM public.staff st
            WHERE st.salon_id = sal.id AND st.role = 'owner' AND st.is_active = true
            ORDER BY st.created_at ASC LIMIT 1
          ) ow ON true
          ORDER BY sal.created_at DESC;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_salon_events(p_session_id uuid, p_salon_id uuid, p_now timestamptz)
        RETURNS TABLE (id uuid, event_type varchar, actor_type varchar, reason varchar, metadata_json jsonb, created_at timestamptz)
        LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
          RETURN QUERY
          SELECT e.id, e.event_type, e.actor_type, e.reason, e.metadata_json, e.created_at
          FROM public.subscription_events e WHERE e.salon_id = p_salon_id ORDER BY e.created_at DESC LIMIT 50;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_salon_payments(p_session_id uuid, p_salon_id uuid, p_now timestamptz)
        RETURNS TABLE (
          id uuid, razorpay_order_id varchar, razorpay_payment_id varchar, razorpay_refund_id varchar,
          amount_paise integer, currency varchar, period_days integer, status varchar, needs_review boolean,
          error_code varchar, captured_at timestamptz, refunded_at timestamptz, created_at timestamptz
        ) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
          RETURN QUERY
          SELECT p.id, p.razorpay_order_id, p.razorpay_payment_id, p.razorpay_refund_id,
                 p.amount_paise, p.currency, p.period_days, p.status, p.needs_review,
                 p.error_code, p.captured_at, p.refunded_at, p.created_at
          FROM public.subscription_payments p WHERE p.salon_id = p_salon_id ORDER BY p.created_at DESC LIMIT 50;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_mutate_subscription(p_session_id uuid, p_salon_id uuid, p_action text, p_days integer, p_reason text, p_now timestamptz)
        RETURNS TABLE (plan varchar, status varchar, expires_at timestamptz)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_sub public.salon_subscriptions%ROWTYPE; v_base timestamptz;
        BEGIN
          IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
          IF NOT EXISTS (SELECT 1 FROM public.salons WHERE id = p_salon_id) THEN RETURN; END IF;
          INSERT INTO public.salon_subscriptions (salon_id, plan, status, updated_at)
          VALUES (p_salon_id, 'free', 'free', p_now) ON CONFLICT (salon_id) DO NOTHING;
          SELECT * INTO v_sub FROM public.salon_subscriptions WHERE salon_id = p_salon_id FOR UPDATE;
          IF p_action = 'grant' THEN
            UPDATE public.salon_subscriptions SET plan='premium', status='active', starts_at=COALESCE(starts_at, p_now), expires_at=p_now + make_interval(days => p_days), revoked_at=NULL, revoke_reason=NULL, updated_by_host_at=p_now, updated_at=p_now WHERE salon_id=p_salon_id RETURNING salon_subscriptions.plan, salon_subscriptions.status, salon_subscriptions.expires_at INTO plan, status, expires_at;
          ELSIF p_action = 'extend' THEN
            v_base := CASE WHEN v_sub.status='active' AND v_sub.expires_at IS NOT NULL AND v_sub.expires_at > p_now THEN v_sub.expires_at ELSE p_now END;
            UPDATE public.salon_subscriptions SET plan='premium', status='active', starts_at=COALESCE(starts_at, p_now), expires_at=v_base + make_interval(days => p_days), updated_by_host_at=p_now, updated_at=p_now WHERE salon_id=p_salon_id RETURNING salon_subscriptions.plan, salon_subscriptions.status, salon_subscriptions.expires_at INTO plan, status, expires_at;
          ELSIF p_action = 'revoke' THEN
            UPDATE public.salon_subscriptions SET status='revoked', revoked_at=p_now, revoke_reason=left(p_reason, 300), updated_by_host_at=p_now, updated_at=p_now WHERE salon_id=p_salon_id RETURNING salon_subscriptions.plan, salon_subscriptions.status, salon_subscriptions.expires_at INTO plan, status, expires_at;
          ELSIF p_action = 'restore' THEN
            v_base := CASE WHEN v_sub.expires_at IS NOT NULL AND v_sub.expires_at > p_now THEN v_sub.expires_at ELSE p_now + make_interval(days => p_days) END;
            UPDATE public.salon_subscriptions SET plan='premium', status='active', expires_at=v_base, revoked_at=NULL, revoke_reason=NULL, updated_by_host_at=p_now, updated_at=p_now WHERE salon_id=p_salon_id RETURNING salon_subscriptions.plan, salon_subscriptions.status, salon_subscriptions.expires_at INTO plan, status, expires_at;
          END IF;
          INSERT INTO public.subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
          VALUES (gen_random_uuid(), p_salon_id, 'host_' || p_action, 'host', left(p_reason, 300), jsonb_build_object('days', p_days, 'expires_at', expires_at), p_now);
          RETURN NEXT;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_list_audit(p_session_id uuid, p_limit integer, p_now timestamptz)
        RETURNS TABLE (id uuid, action varchar, target_salon_id uuid, metadata_json jsonb, created_at timestamptz)
        LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
          RETURN QUERY
          SELECT a.id, a.action, a.target_salon_id, a.metadata_json, a.created_at
          FROM public.host_admin_audit_logs a ORDER BY a.created_at DESC LIMIT LEAST(GREATEST(p_limit, 1), 200);
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_export_payments(p_session_id uuid, p_now timestamptz)
        RETURNS TABLE (
          payment_row_id uuid, salon_id uuid, salon_name varchar, razorpay_order_id varchar,
          razorpay_payment_id varchar, razorpay_refund_id varchar, amount_paise integer, currency varchar,
          period_days integer, status varchar, needs_review boolean, error_code varchar,
          captured_at timestamptz, refunded_at timestamptz, created_at timestamptz
        ) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
          RETURN QUERY
          SELECT p.id, p.salon_id, s.name, p.razorpay_order_id, p.razorpay_payment_id, p.razorpay_refund_id,
                 p.amount_paise, p.currency, p.period_days, p.status, p.needs_review, p.error_code,
                 p.captured_at, p.refunded_at, p.created_at
          FROM public.subscription_payments p JOIN public.salons s ON s.id = p.salon_id
          ORDER BY p.created_at DESC;
        END;
        $$;
        """,
        # ---- Narrow webhook & reconciliation SECURITY DEFINER functions ----
        """
        CREATE OR REPLACE FUNCTION lf_claim_razorpay_event(p_event_id text, p_event_type text, p_summary jsonb, p_now timestamptz)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
          INSERT INTO public.razorpay_webhook_events (id, event_id, event_type, status, payload_summary_json, received_at)
          VALUES (gen_random_uuid(), left(p_event_id, 120), left(p_event_type, 80), 'processing', COALESCE(p_summary, '{}'::jsonb), p_now);
          RETURN true;
        EXCEPTION WHEN unique_violation THEN
          RETURN false;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_finish_razorpay_event(p_event_id text, p_status text, p_now timestamptz)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          UPDATE public.razorpay_webhook_events SET status = p_status, processed_at = p_now WHERE event_id = p_event_id;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_list_pending_payment_orders(p_limit integer)
        RETURNS TABLE (razorpay_order_id varchar) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT p.razorpay_order_id FROM public.subscription_payments p
          WHERE p.status IN ('created','failed') ORDER BY p.created_at ASC LIMIT LEAST(GREATEST(p_limit, 1), 100);
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_webhook_apply_payment(p_order_id text, p_payment_id text, p_amount integer, p_currency text, p_source text, p_now timestamptz)
        RETURNS TABLE (outcome text, salon_id uuid) LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_pay public.subscription_payments%ROWTYPE; v_sub public.salon_subscriptions%ROWTYPE; v_base timestamptz;
        BEGIN
          SELECT * INTO v_pay FROM public.subscription_payments WHERE razorpay_order_id = p_order_id FOR UPDATE;
          IF NOT FOUND THEN RETURN QUERY SELECT 'order_not_found'::text, NULL::uuid; RETURN; END IF;
          IF v_pay.status = 'refunded' THEN RETURN QUERY SELECT 'already_refunded'::text, v_pay.salon_id; RETURN; END IF;
          IF v_pay.status = 'captured' AND (p_payment_id IS NULL OR v_pay.razorpay_payment_id = p_payment_id) THEN
            RETURN QUERY SELECT 'duplicate_ignored'::text, v_pay.salon_id; RETURN;
          END IF;
          IF p_amount IS NOT NULL AND p_amount <> v_pay.amount_paise THEN
            UPDATE public.subscription_payments SET error_code='amount_mismatch', needs_review=true WHERE id=v_pay.id;
            INSERT INTO public.subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
            VALUES (gen_random_uuid(), v_pay.salon_id, 'payment_amount_mismatch', p_source, 'Expected ' || v_pay.amount_paise || ' got ' || p_amount, jsonb_build_object('order_id', p_order_id, 'payment_id', p_payment_id), p_now);
            RETURN QUERY SELECT 'amount_mismatch'::text, v_pay.salon_id; RETURN;
          END IF;
          IF p_currency IS NOT NULL AND upper(p_currency) <> upper(v_pay.currency) THEN
            UPDATE public.subscription_payments SET error_code='currency_mismatch', needs_review=true WHERE id=v_pay.id;
            RETURN QUERY SELECT 'currency_mismatch'::text, v_pay.salon_id; RETURN;
          END IF;
          UPDATE public.subscription_payments SET status='captured', razorpay_payment_id=COALESCE(p_payment_id, razorpay_payment_id), error_code=NULL, captured_at=p_now WHERE id=v_pay.id;
          INSERT INTO public.salon_subscriptions (salon_id, plan, status, updated_at) VALUES (v_pay.salon_id, 'free', 'free', p_now) ON CONFLICT (salon_id) DO NOTHING;
          SELECT * INTO v_sub FROM public.salon_subscriptions WHERE salon_id = v_pay.salon_id FOR UPDATE;
          IF v_sub.status = 'revoked' THEN
            UPDATE public.subscription_payments SET needs_review=true WHERE id=v_pay.id;
            INSERT INTO public.subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
            VALUES (gen_random_uuid(), v_pay.salon_id, 'payment_held_revoked', p_source, 'Payment captured while revoked; manual host review required.', jsonb_build_object('order_id', p_order_id, 'payment_id', p_payment_id, 'amount_paise', v_pay.amount_paise), p_now);
            RETURN QUERY SELECT 'held_revoked'::text, v_pay.salon_id; RETURN;
          END IF;
          v_base := CASE WHEN v_sub.status='active' AND v_sub.expires_at IS NOT NULL AND v_sub.expires_at > p_now THEN v_sub.expires_at ELSE p_now END;
          UPDATE public.salon_subscriptions SET plan='premium', status='active', starts_at=COALESCE(starts_at, p_now), expires_at=v_base + make_interval(days => v_pay.period_days), updated_at=p_now WHERE salon_id=v_pay.salon_id;
          INSERT INTO public.subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
          VALUES (gen_random_uuid(), v_pay.salon_id, 'activated_by_payment', p_source, 'Premium activated/extended by ' || v_pay.period_days || ' day(s).', jsonb_build_object('order_id', p_order_id, 'payment_id', p_payment_id), p_now);
          RETURN QUERY SELECT 'activated'::text, v_pay.salon_id;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_webhook_apply_failure(p_order_id text, p_payment_id text, p_err text, p_now timestamptz)
        RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_pay public.subscription_payments%ROWTYPE;
        BEGIN
          IF p_order_id IS NULL THEN RETURN 'order_not_found'; END IF;
          SELECT * INTO v_pay FROM public.subscription_payments WHERE razorpay_order_id = p_order_id FOR UPDATE;
          IF NOT FOUND THEN RETURN 'order_not_found'; END IF;
          IF v_pay.status IN ('captured','refunded') THEN RETURN 'already_final'; END IF;
          UPDATE public.subscription_payments SET status='failed', razorpay_payment_id=COALESCE(razorpay_payment_id, p_payment_id), error_code=left(COALESCE(p_err,'payment_failed'), 80) WHERE id=v_pay.id;
          INSERT INTO public.subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
          VALUES (gen_random_uuid(), v_pay.salon_id, 'payment_failed', 'webhook', left(COALESCE(p_err,'payment_failed'), 80), jsonb_build_object('order_id', p_order_id, 'payment_id', p_payment_id), p_now);
          RETURN 'failed_recorded';
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_webhook_apply_refund(p_payment_id text, p_refund_id text, p_now timestamptz)
        RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_pay public.subscription_payments%ROWTYPE;
        BEGIN
          SELECT * INTO v_pay FROM public.subscription_payments WHERE razorpay_payment_id = p_payment_id FOR UPDATE;
          IF NOT FOUND THEN RETURN 'payment_not_found'; END IF;
          IF v_pay.status = 'refunded' AND v_pay.razorpay_refund_id = p_refund_id THEN RETURN 'duplicate_ignored'; END IF;
          UPDATE public.subscription_payments SET status='refunded', razorpay_refund_id=p_refund_id, refunded_at=p_now, needs_review=true WHERE id=v_pay.id;
          INSERT INTO public.subscription_events (id, salon_id, event_type, actor_type, reason, metadata_json, created_at)
          VALUES (gen_random_uuid(), v_pay.salon_id, 'refund_recorded', 'webhook', 'Refund ' || p_refund_id || ' processed; flagged for host review.', jsonb_build_object('order_id', v_pay.razorpay_order_id, 'payment_id', p_payment_id, 'refund_id', p_refund_id), p_now);
          RETURN 'refunded';
        END;
        $$;
        """,
        # ---- Grants / revokes for loyalty_app ----
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'loyalty_app') THEN
            REVOKE ALL ON TABLE host_admins, host_admin_recovery_codes, host_admin_sessions, host_admin_audit_logs, razorpay_webhook_events FROM loyalty_app;
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE salon_subscriptions, subscription_payments TO loyalty_app;
            GRANT SELECT, INSERT ON TABLE subscription_events TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_create_singleton(text, text) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_reset_2fa(timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_get() TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_set_lock(integer, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_save_totp(text, timestamptz, integer) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_replace_recovery_codes(text[], timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_consume_recovery_code(text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_create_session(uuid, text, text, timestamptz, text, text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_session_active(uuid, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_find_refresh(text) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_revoke_refresh(text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_audit(text, text, jsonb, text, text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_list_salons(uuid, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_salon_events(uuid, uuid, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_salon_payments(uuid, uuid, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_mutate_subscription(uuid, uuid, text, integer, text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_list_audit(uuid, integer, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_host_export_payments(uuid, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_claim_razorpay_event(text, text, jsonb, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_finish_razorpay_event(text, text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_list_pending_payment_orders(integer) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_webhook_apply_payment(text, text, integer, text, text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_webhook_apply_failure(text, text, text, timestamptz) TO loyalty_app;
            GRANT EXECUTE ON FUNCTION lf_webhook_apply_refund(text, text, timestamptz) TO loyalty_app;
          END IF;
        END $$;
        """,
    ]
    for s in stmts:
        bind.execute(sa.text(s))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for fn in (
        "lf_webhook_apply_refund(text, text, timestamptz)",
        "lf_webhook_apply_failure(text, text, text, timestamptz)",
        "lf_webhook_apply_payment(text, text, integer, text, text, timestamptz)",
        "lf_list_pending_payment_orders(integer)",
        "lf_finish_razorpay_event(text, text, timestamptz)",
        "lf_claim_razorpay_event(text, text, jsonb, timestamptz)",
        "lf_host_export_payments(uuid, timestamptz)",
        "lf_host_list_audit(uuid, integer, timestamptz)",
        "lf_host_mutate_subscription(uuid, uuid, text, integer, text, timestamptz)",
        "lf_host_salon_payments(uuid, uuid, timestamptz)",
        "lf_host_salon_events(uuid, uuid, timestamptz)",
        "lf_host_list_salons(uuid, timestamptz)",
        "lf_host_audit(text, text, jsonb, text, text, timestamptz)",
        "lf_host_revoke_refresh(text, timestamptz)",
        "lf_host_find_refresh(text)",
        "lf_host_session_active(uuid, timestamptz)",
        "lf_host_create_session(uuid, text, text, timestamptz, text, text, timestamptz)",
        "lf_host_consume_recovery_code(text, timestamptz)",
        "lf_host_replace_recovery_codes(text[], timestamptz)",
        "lf_host_save_totp(text, timestamptz, integer)",
        "lf_host_set_lock(integer, timestamptz)",
        "lf_host_get()",
        "lf_host_reset_2fa(timestamptz)",
        "lf_host_create_singleton(text, text)",
    ):
        bind.execute(sa.text(f"DROP FUNCTION IF EXISTS {fn}"))
    for tbl in (
        "subscription_events",
        "subscription_payments",
        "salon_subscriptions",
        "razorpay_webhook_events",
        "host_admin_audit_logs",
        "host_admin_sessions",
        "host_admin_recovery_codes",
        "host_admins",
    ):
        bind.execute(sa.text(f"DROP TABLE IF EXISTS {tbl}"))
