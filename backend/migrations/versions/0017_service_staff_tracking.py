"""Add optional staff & service tracking (locked immutable snapshots once saved, RLS-enforced).

Revision ID: 0017_service_staff_tracking
Revises: 0016_host_admin_subscriptions
Create Date: 2026-12-28
"""
import sqlalchemy as sa
from alembic import op

revision = "0017_service_staff_tracking"
down_revision = "0016_host_admin_subscriptions"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    stmts = [
        # ---- Additive salon setting (OFF by default) ----
        """
        ALTER TABLE salons
            ADD COLUMN IF NOT EXISTS track_staff_services BOOLEAN NOT NULL DEFAULT FALSE
        """,
        # ---- Additive visit tracking columns (all existing rows remain 'not_tracked') ----
        """
        ALTER TABLE visits
            ADD COLUMN IF NOT EXISTS tracking_enabled_at_visit BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS details_status VARCHAR(16) NOT NULL DEFAULT 'not_tracked',
            ADD COLUMN IF NOT EXISTS details_saved_at TIMESTAMPTZ NULL,
            ADD COLUMN IF NOT EXISTS details_skipped_at TIMESTAMPTZ NULL,
            ADD COLUMN IF NOT EXISTS details_saved_by_staff_id UUID NULL REFERENCES staff(id) ON DELETE SET NULL
        """,
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'ck_visit_details_status'
            ) THEN
                ALTER TABLE visits
                    ADD CONSTRAINT ck_visit_details_status
                    CHECK (details_status IN ('not_tracked', 'pending', 'saved', 'skipped'));
            END IF;
        END $$;
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_visits_salon_pending_details
            ON visits (salon_id, details_status, stamped_at)
            WHERE status = 'stamped' AND details_status = 'pending'
        """,
        # ---- Non-login service staff table (separate from staff login accounts) ----
        """
        CREATE TABLE IF NOT EXISTS service_staff (
            id UUID PRIMARY KEY,
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            name VARCHAR(120) NOT NULL CHECK (length(trim(name)) > 0),
            phone VARCHAR(32) NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_service_staff_salon_id ON service_staff (salon_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_service_staff_salon_active_name
            ON service_staff (salon_id, is_active, name)
        """,
        # ---- Immutable per-visit service & staff snapshot table ----
        """
        CREATE TABLE IF NOT EXISTS visit_services (
            id UUID PRIMARY KEY,
            salon_id UUID NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
            visit_id UUID NOT NULL REFERENCES visits(id) ON DELETE CASCADE,
            service_id UUID NULL REFERENCES salon_services(id) ON DELETE SET NULL,
            service_staff_id UUID NULL REFERENCES service_staff(id) ON DELETE SET NULL,
            service_name_snapshot VARCHAR(120) NOT NULL,
            price_minor_snapshot INTEGER NOT NULL CHECK (price_minor_snapshot >= 0),
            currency_snapshot VARCHAR(3) NOT NULL DEFAULT 'INR',
            staff_name_snapshot VARCHAR(120) NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_visit_services_salon_id ON visit_services (salon_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_visit_services_visit_id ON visit_services (visit_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_visit_services_salon_visit
            ON visit_services (salon_id, visit_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_visit_services_salon_staff
            ON visit_services (salon_id, service_staff_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_visit_services_salon_service
            ON visit_services (salon_id, service_id)
        """,
        # ---- Immutability triggers: once details are saved, they cannot be altered ----
        """
        CREATE OR REPLACE FUNCTION lf_block_visit_service_update()
        RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'visit_services rows are immutable once saved and cannot be updated';
        END;
        $$
        """,
        """
        DROP TRIGGER IF EXISTS trg_visit_services_immutable ON visit_services
        """,
        """
        CREATE TRIGGER trg_visit_services_immutable
            BEFORE UPDATE ON visit_services
            FOR EACH ROW EXECUTE FUNCTION lf_block_visit_service_update()
        """,
        """
        CREATE OR REPLACE FUNCTION lf_guard_visit_details_lock()
        RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.details_status = 'saved' THEN
                IF NEW.details_status IS DISTINCT FROM 'saved'
                   OR NEW.details_saved_at IS DISTINCT FROM OLD.details_saved_at
                   OR NEW.details_saved_by_staff_id IS DISTINCT FROM OLD.details_saved_by_staff_id
                   OR NEW.service_id IS DISTINCT FROM OLD.service_id THEN
                    RAISE EXCEPTION 'Saved visit details are locked and cannot be changed';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$
        """,
        """
        DROP TRIGGER IF EXISTS trg_visits_details_lock ON visits
        """,
        """
        CREATE TRIGGER trg_visits_details_lock
            BEFORE UPDATE ON visits
            FOR EACH ROW EXECUTE FUNCTION lf_guard_visit_details_lock()
        """,
        # ---- Strict Row-Level Security (no app.mode bypass) ----
        """
        ALTER TABLE service_staff ENABLE ROW LEVEL SECURITY
        """,
        """
        ALTER TABLE service_staff FORCE ROW LEVEL SECURITY
        """,
        """
        DROP POLICY IF EXISTS service_staff_tenant_isolation ON service_staff
        """,
        """
        CREATE POLICY service_staff_tenant_isolation ON service_staff
            USING (salon_id = app_current_salon_id())
            WITH CHECK (salon_id = app_current_salon_id())
        """,
        """
        ALTER TABLE visit_services ENABLE ROW LEVEL SECURITY
        """,
        """
        ALTER TABLE visit_services FORCE ROW LEVEL SECURITY
        """,
        """
        DROP POLICY IF EXISTS visit_services_tenant_select ON visit_services
        """,
        """
        DROP POLICY IF EXISTS visit_services_tenant_insert ON visit_services
        """,
        """
        CREATE POLICY visit_services_tenant_select ON visit_services
            FOR SELECT USING (salon_id = app_current_salon_id())
        """,
        """
        CREATE POLICY visit_services_tenant_insert ON visit_services
            FOR INSERT WITH CHECK (salon_id = app_current_salon_id())
        """,
        # ---- Grants for restricted runtime role loyalty_app ----
        """
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE service_staff TO loyalty_app
        """,
        """
        GRANT SELECT, INSERT ON TABLE visit_services TO loyalty_app
        """,
        """
        REVOKE UPDATE, DELETE ON TABLE visit_services FROM loyalty_app
        """,
    ]

    for stmt in stmts:
        bind.execute(sa.text(stmt))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    for stmt in (
        "DROP TRIGGER IF EXISTS trg_visits_details_lock ON visits",
        "DROP FUNCTION IF EXISTS lf_guard_visit_details_lock()",
        "DROP TRIGGER IF EXISTS trg_visit_services_immutable ON visit_services",
        "DROP FUNCTION IF EXISTS lf_block_visit_service_update()",
        "DROP TABLE IF EXISTS visit_services",
        "DROP TABLE IF EXISTS service_staff",
        "DROP INDEX IF EXISTS ix_visits_salon_pending_details",
        "ALTER TABLE visits DROP CONSTRAINT IF EXISTS ck_visit_details_status",
        "ALTER TABLE visits DROP COLUMN IF EXISTS details_saved_by_staff_id",
        "ALTER TABLE visits DROP COLUMN IF EXISTS details_skipped_at",
        "ALTER TABLE visits DROP COLUMN IF EXISTS details_saved_at",
        "ALTER TABLE visits DROP COLUMN IF EXISTS details_status",
        "ALTER TABLE visits DROP COLUMN IF EXISTS tracking_enabled_at_visit",
        "ALTER TABLE salons DROP COLUMN IF EXISTS track_staff_services",
    ):
        bind.execute(sa.text(stmt))
