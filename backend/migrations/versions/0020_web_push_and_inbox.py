"""Add Web Push subscriptions, customer updates inbox, monthly push quota, and push queue support.

Revision ID: 0020_web_push_and_inbox
Revises: 0019_host_ops_and_email_cfg
Create Date: 2026-12-28
"""
from alembic import op

revision = "0020_web_push_and_inbox"
down_revision = "0019_host_ops_and_email_cfg"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    stmts = [
        # ---- Additive salon & profile columns ----
        """
        ALTER TABLE salons
            ADD COLUMN IF NOT EXISTS push_reminders_enabled BOOLEAN NOT NULL DEFAULT true,
            ADD COLUMN IF NOT EXISTS monthly_push_limit INTEGER NOT NULL DEFAULT 200
        """,
        """
        ALTER TABLE salons DROP CONSTRAINT IF EXISTS ck_salons_monthly_push_limit
        """,
        """
        ALTER TABLE salons
            ADD CONSTRAINT ck_salons_monthly_push_limit
            CHECK (monthly_push_limit >= 0 AND monthly_push_limit <= 50000)
        """,
        """
        ALTER TABLE customer_profiles
            ADD COLUMN IF NOT EXISTS push_ok BOOLEAN NOT NULL DEFAULT false
        """,
        # ---- Expand salon_updates for Web Push + honest push-service acceptance counts ----
        """
        ALTER TABLE salon_updates
            ADD COLUMN IF NOT EXISTS kind VARCHAR(24) NOT NULL DEFAULT 'salon_update',
            ADD COLUMN IF NOT EXISTS send_push BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS push_target_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS push_queued_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS push_accepted_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS push_failed_count INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS push_unsubscribed_count INTEGER NOT NULL DEFAULT 0
        """,
        """
        ALTER TABLE salon_updates DROP CONSTRAINT IF EXISTS ck_salon_updates_kind
        """,
        """
        ALTER TABLE salon_updates
            ADD CONSTRAINT ck_salon_updates_kind
            CHECK (kind IN ('salon_update','birthday','winback','service_reminder'))
        """,
        # ---- Expand consent_records channel check for push opt-in / opt-out ----
        """
        ALTER TABLE consent_records DROP CONSTRAINT IF EXISTS ck_consent_channel
        """,
        """
        ALTER TABLE consent_records
            ADD CONSTRAINT ck_consent_channel
            CHECK (channel IN ('email','sms','terms','push'))
        """,
        # ---- Push subscriptions (tenant RLS on salon_id) ----
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id UUID PRIMARY KEY,
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
            endpoint TEXT NOT NULL,
            endpoint_hash VARCHAR(64) NOT NULL,
            p256dh VARCHAR(255) NOT NULL,
            auth VARCHAR(128) NOT NULL,
            user_agent VARCHAR(255) NULL,
            is_active BOOLEAN NOT NULL DEFAULT true,
            failure_count INTEGER NOT NULL DEFAULT 0,
            last_error VARCHAR(255) NULL,
            last_accepted_at TIMESTAMPTZ NULL,
            deactivated_at TIMESTAMPTZ NULL,
            deactivated_reason VARCHAR(64) NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_push_sub_salon_cust_ep UNIQUE (salon_id, customer_id, endpoint_hash)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_push_sub_salon_cust_active
            ON push_subscriptions (salon_id, customer_id, is_active)
        """,
        """
        ALTER TABLE push_subscriptions ENABLE ROW LEVEL SECURITY
        """,
        """
        ALTER TABLE push_subscriptions FORCE ROW LEVEL SECURITY
        """,
        """
        DROP POLICY IF EXISTS push_subscriptions_tenant ON push_subscriptions
        """,
        """
        CREATE POLICY push_subscriptions_tenant ON push_subscriptions
            USING (salon_id = NULLIF(current_setting('app.salon_id', true), '')::uuid)
            WITH CHECK (salon_id = NULLIF(current_setting('app.salon_id', true), '')::uuid)
        """,
        """
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE push_subscriptions TO loyalty_app
        """,
        # ---- Customer Updates Inbox (tenant RLS on salon_id) ----
        """
        CREATE TABLE IF NOT EXISTS customer_inbox_items (
            id UUID PRIMARY KEY,
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            customer_id UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
            update_id UUID NULL REFERENCES salon_updates(id) ON DELETE SET NULL,
            kind VARCHAR(24) NOT NULL DEFAULT 'salon_update'
                CHECK (kind IN ('salon_update','birthday','winback','service_reminder')),
            key VARCHAR(96) NOT NULL,
            title VARCHAR(120) NOT NULL,
            body TEXT NOT NULL,
            read_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_inbox_customer_key UNIQUE (customer_id, key)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_inbox_salon_cust_created
            ON customer_inbox_items (salon_id, customer_id, created_at DESC)
        """,
        """
        ALTER TABLE customer_inbox_items ENABLE ROW LEVEL SECURITY
        """,
        """
        ALTER TABLE customer_inbox_items FORCE ROW LEVEL SECURITY
        """,
        """
        DROP POLICY IF EXISTS customer_inbox_items_tenant ON customer_inbox_items
        """,
        """
        CREATE POLICY customer_inbox_items_tenant ON customer_inbox_items
            USING (salon_id = NULLIF(current_setting('app.salon_id', true), '')::uuid)
            WITH CHECK (salon_id = NULLIF(current_setting('app.salon_id', true), '')::uuid)
        """,
        """
        GRANT SELECT, INSERT, UPDATE ON TABLE customer_inbox_items TO loyalty_app
        """,
        """
        REVOKE DELETE ON TABLE customer_inbox_items FROM loyalty_app
        """,
        # ---- Monthly Web Push usage counter per salon (tenant RLS on salon_id) ----
        """
        CREATE TABLE IF NOT EXISTS salon_push_usage (
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            usage_month VARCHAR(7) NOT NULL,
            accepted_count INTEGER NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
            failed_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (salon_id, usage_month)
        )
        """,
        """
        ALTER TABLE salon_push_usage ENABLE ROW LEVEL SECURITY
        """,
        """
        ALTER TABLE salon_push_usage FORCE ROW LEVEL SECURITY
        """,
        """
        DROP POLICY IF EXISTS salon_push_usage_tenant ON salon_push_usage
        """,
        """
        CREATE POLICY salon_push_usage_tenant ON salon_push_usage
            USING (salon_id = NULLIF(current_setting('app.salon_id', true), '')::uuid)
            WITH CHECK (salon_id = NULLIF(current_setting('app.salon_id', true), '')::uuid)
        """,
        """
        GRANT SELECT, INSERT, UPDATE ON TABLE salon_push_usage TO loyalty_app
        """,
        """
        REVOKE DELETE ON TABLE salon_push_usage FROM loyalty_app
        """,
        # ---- Expand messages queue for Web Push channel ----
        """
        ALTER TABLE messages
            ADD COLUMN IF NOT EXISTS subscription_id UUID NULL REFERENCES push_subscriptions(id) ON DELETE SET NULL
        """,
        """
        ALTER TABLE messages DROP CONSTRAINT IF EXISTS ck_messages_channel
        """,
        """
        ALTER TABLE messages
            ADD CONSTRAINT ck_messages_channel
            CHECK (channel IN ('email','sms','push'))
        """,
    ]
    for stmt in stmts:
        op.execute(stmt)


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # Additive-only safety: preserve customer inbox & subscription records unless manually cleaned up.
    op.execute("ALTER TABLE messages DROP CONSTRAINT IF EXISTS ck_messages_channel")
    op.execute("ALTER TABLE messages ADD CONSTRAINT ck_messages_channel CHECK (channel IN ('email','sms','push'))")
