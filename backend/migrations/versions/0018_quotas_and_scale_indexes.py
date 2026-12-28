"""Add per-salon SMS daily quota, global SMS quota table, message quota index, and host-admin quota RPCs.

Revision ID: 0018_quotas_and_scale_indexes
Revises: 0017_service_staff_tracking
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = "0018_quotas_and_scale_indexes"
down_revision = "0017_service_staff_tracking"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    stmts = [
        # ---- Per-salon daily SMS quota (default 50/day, controlled strictly by host admin) ----
        """
        ALTER TABLE salons
            ADD COLUMN IF NOT EXISTS daily_sms_limit INTEGER NOT NULL DEFAULT 50
        """,
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_salons_daily_sms_limit') THEN
                ALTER TABLE salons
                    ADD CONSTRAINT ck_salons_daily_sms_limit
                    CHECK (daily_sms_limit >= 0 AND daily_sms_limit <= 50000);
            END IF;
        END $$;
        """,
        # Allow host admin to set daily_email_limit = 0 to pause a salon's marketing emails without deleting data.
        """
        ALTER TABLE salons DROP CONSTRAINT IF EXISTS ck_salons_daily_email_limit
        """,
        """
        ALTER TABLE salons
            ADD CONSTRAINT ck_salons_daily_email_limit
            CHECK (daily_email_limit >= 0 AND daily_email_limit <= 50000)
        """,
        # ---- Shared global SMS daily quota usage (reserves OTP headroom) ----
        """
        CREATE TABLE IF NOT EXISTS sms_quota_usage (
            usage_date DATE PRIMARY KEY,
            transactional_sent INTEGER NOT NULL DEFAULT 0 CHECK (transactional_sent >= 0),
            marketing_sent INTEGER NOT NULL DEFAULT 0 CHECK (marketing_sent >= 0),
            daily_cap INTEGER NOT NULL DEFAULT 200 CHECK (daily_cap >= 1),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        GRANT SELECT, INSERT, UPDATE ON TABLE sms_quota_usage TO loyalty_app
        """,
        """
        REVOKE DELETE ON TABLE sms_quota_usage FROM loyalty_app
        """,
        # ---- Composite index for fast per-salon daily email & SMS quota counting ----
        """
        CREATE INDEX IF NOT EXISTS ix_messages_salon_chan_status_sent
            ON messages (salon_id, channel, status, sent_at)
        """,
        # ---- Narrow SECURITY DEFINER host-admin RPCs (session-verified) ----
        """
        CREATE OR REPLACE FUNCTION lf_host_salon_quotas(p_session_id uuid, p_salon_id uuid, p_now timestamptz)
        RETURNS TABLE (
            daily_email_limit integer,
            daily_sms_limit integer,
            email_sent_today integer,
            sms_sent_today integer
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE v_day_start timestamptz;
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            v_day_start := date_trunc('day', p_now AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
            RETURN QUERY
            SELECT
                s.daily_email_limit,
                s.daily_sms_limit,
                COALESCE((
                    SELECT count(*)::integer FROM public.messages m
                    WHERE m.salon_id = s.id AND m.channel = 'email' AND m.priority = 'marketing'
                      AND m.status = 'sent' AND m.sent_at >= v_day_start
                ), 0),
                COALESCE((
                    SELECT count(*)::integer FROM public.messages m
                    WHERE m.salon_id = s.id AND m.channel = 'sms' AND m.priority = 'marketing'
                      AND m.status = 'sent' AND m.sent_at >= v_day_start
                ), 0)
            FROM public.salons s
            WHERE s.id = p_salon_id;
        END;
        $$;
        """,
        """
        CREATE OR REPLACE FUNCTION lf_host_update_salon_quotas(
            p_session_id uuid,
            p_salon_id uuid,
            p_email_limit integer,
            p_sms_limit integer,
            p_now timestamptz
        )
        RETURNS TABLE (daily_email_limit integer, daily_sms_limit integer)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.lf_host_session_active(p_session_id, p_now) THEN RETURN; END IF;
            IF p_email_limit < 0 OR p_email_limit > 50000 OR p_sms_limit < 0 OR p_sms_limit > 50000 THEN
                RAISE EXCEPTION 'Quota limits must be between 0 and 50000';
            END IF;
            RETURN QUERY
            UPDATE public.salons s
               SET daily_email_limit = p_email_limit,
                   daily_sms_limit = p_sms_limit,
                   updated_at = p_now
             WHERE s.id = p_salon_id
            RETURNING s.daily_email_limit, s.daily_sms_limit;
        END;
        $$;
        """,
        """
        REVOKE ALL ON FUNCTION lf_host_salon_quotas(uuid, uuid, timestamptz) FROM PUBLIC
        """,
        """
        REVOKE ALL ON FUNCTION lf_host_update_salon_quotas(uuid, uuid, integer, integer, timestamptz) FROM PUBLIC
        """,
        """
        GRANT EXECUTE ON FUNCTION lf_host_salon_quotas(uuid, uuid, timestamptz) TO loyalty_app
        """,
        """
        GRANT EXECUTE ON FUNCTION lf_host_update_salon_quotas(uuid, uuid, integer, integer, timestamptz) TO loyalty_app
        """,
    ]

    for stmt in stmts:
        bind.execute(sa.text(stmt))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    for stmt in (
        "DROP FUNCTION IF EXISTS lf_host_update_salon_quotas(uuid, uuid, integer, integer, timestamptz)",
        "DROP FUNCTION IF EXISTS lf_host_salon_quotas(uuid, uuid, timestamptz)",
        "DROP INDEX IF EXISTS ix_messages_salon_chan_status_sent",
        "DROP TABLE IF EXISTS sms_quota_usage",
        "ALTER TABLE salons DROP CONSTRAINT IF EXISTS ck_salons_daily_sms_limit",
        "ALTER TABLE salons DROP COLUMN IF EXISTS daily_sms_limit",
    ):
        bind.execute(sa.text(stmt))
