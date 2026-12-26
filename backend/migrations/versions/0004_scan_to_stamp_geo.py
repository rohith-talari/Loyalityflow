"""Transition to direct geofenced scan-to-stamp (remove pending visits/challenges/staff approval fields).

Revision ID: 0004_scan_to_stamp_geo
Revises: 0003_customer_auth_badges
Create Date: 2026-12-26
"""
import hashlib
import uuid
from datetime import timedelta
from alembic import op
import sqlalchemy as sa
from app.db_types import GUID, UTCDateTime

revision = "0004_scan_to_stamp_geo"
down_revision = "0003_customer_auth_badges"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    # --- salons: add geofence location + radius; remove pending_session_seconds / require_pending_checkin ---
    with op.batch_alter_table("salons") as batch:
        batch.add_column(sa.Column("latitude", sa.Float(), nullable=True))
        batch.add_column(sa.Column("longitude", sa.Float(), nullable=True))
        batch.add_column(sa.Column("geofence_radius_meters", sa.Integer(), nullable=False, server_default="100"))
        if dialect != "sqlite":
            batch.drop_constraint("ck_salons_pending_ttl", type_="check")
        batch.drop_column("pending_session_seconds")
        batch.drop_column("require_pending_checkin")
        if dialect != "sqlite":
            batch.create_check_constraint(
                "ck_salons_geofence_radius",
                "geofence_radius_meters >= 10 AND geofence_radius_meters <= 5000",
            )

    # --- visits: remove uncredited legacy rows, convert approved -> stamped, add geo + void fields ---
    bind.execute(sa.text("DELETE FROM visits WHERE status IN ('pending', 'rejected', 'expired')"))

    with op.batch_alter_table("visits") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_visit_source", type_="check")
            batch.drop_constraint("ck_visit_status", type_="check")
        batch.add_column(sa.Column("latitude", sa.Float(), nullable=True))
        batch.add_column(sa.Column("longitude", sa.Float(), nullable=True))
        batch.add_column(sa.Column("accuracy_meters", sa.Float(), nullable=True))
        batch.add_column(sa.Column("distance_meters", sa.Float(), nullable=True))
        batch.add_column(sa.Column("stamped_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("voided_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("voided_by_staff_id", GUID(), nullable=True))
        batch.add_column(sa.Column("void_reason", sa.String(255), nullable=True))

    bind.execute(
        sa.text(
            "UPDATE visits SET status = 'stamped', source = 'qr_scan', "
            "stamped_at = COALESCE(approved_at, created_at) WHERE status = 'approved'"
        )
    )

    # Drop legacy indexes before recreating visits table cleanly.
    op.drop_index("ix_visits_expires_at", table_name="visits")
    op.drop_index("ix_visit_customer_salon_status_approved", table_name="visits")

    if dialect == "postgresql":
        with op.batch_alter_table("visits") as batch:
            batch.alter_column("stamped_at", existing_type=UTCDateTime(), nullable=False)
            batch.drop_column("challenge_hash")
            batch.drop_column("expires_at")
            batch.drop_column("approved_by_staff_id")
            batch.drop_column("rejected_by_staff_id")
            batch.drop_column("rejection_reason")
            batch.drop_column("approved_at")
            batch.drop_column("rejected_at")
            batch.create_foreign_key(
                "fk_visits_voided_by_staff_id",
                "staff",
                ["voided_by_staff_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch.create_check_constraint("ck_visit_source", "source IN ('qr_scan')")
            batch.create_check_constraint("ck_visit_status", "status IN ('stamped','voided')")
            batch.create_index(
                "ix_visit_customer_salon_status_stamped",
                ["customer_id", "salon_id", "status", "stamped_at"],
            )
    else:
        with op.batch_alter_table("visits", recreate="always") as batch:
            batch.alter_column("stamped_at", existing_type=UTCDateTime(), nullable=False)
            batch.drop_column("challenge_hash")
            batch.drop_column("expires_at")
            batch.drop_column("approved_by_staff_id")
            batch.drop_column("rejected_by_staff_id")
            batch.drop_column("rejection_reason")
            batch.drop_column("approved_at")
            batch.drop_column("rejected_at")
            batch.create_check_constraint("ck_visit_source", "source IN ('qr_scan')")
            batch.create_check_constraint("ck_visit_status", "status IN ('stamped','voided')")
            batch.create_index(
                "ix_visit_customer_salon_status_stamped",
                ["customer_id", "salon_id", "status", "stamped_at"],
            )

    op.execute(
        "CREATE UNIQUE INDEX uq_visits_customer_qr_stamped "
        "ON visits (customer_id, daily_qr_id) WHERE status = 'stamped'"
    )


def downgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    op.execute("DROP INDEX IF EXISTS uq_visits_customer_qr_stamped")
    op.drop_index("ix_visit_customer_salon_status_stamped", table_name="visits")

    with op.batch_alter_table("visits") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_visit_source", type_="check")
            batch.drop_constraint("ck_visit_status", type_="check")
        batch.add_column(sa.Column("challenge_hash", sa.String(64), nullable=True))
        batch.add_column(sa.Column("expires_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("approved_by_staff_id", GUID(), nullable=True))
        batch.add_column(sa.Column("rejected_by_staff_id", GUID(), nullable=True))
        batch.add_column(sa.Column("rejection_reason", sa.String(255), nullable=True))
        batch.add_column(sa.Column("approved_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("rejected_at", UTCDateTime(), nullable=True))

    rows = bind.execute(sa.text("SELECT id, stamped_at, created_at FROM visits")).fetchall()
    for vid, stamped_at, created_at in rows:
        base_dt = stamped_at or created_at
        ch = hashlib.sha256(f"legacy:{vid}:{uuid.uuid4()}".encode("utf-8")).hexdigest()
        bind.execute(
            sa.text(
                "UPDATE visits SET status = 'approved', source = 'daily_qr', "
                "approved_at = :st, expires_at = :ex, challenge_hash = :ch WHERE id = :id"
            ),
            {"st": base_dt, "ex": base_dt + timedelta(seconds=60), "ch": ch, "id": vid},
        )
    bind.execute(sa.text("DELETE FROM visits WHERE status = 'voided'"))

    with op.batch_alter_table("visits") as batch:
        batch.alter_column("challenge_hash", existing_type=sa.String(64), nullable=False)
        batch.alter_column("expires_at", existing_type=UTCDateTime(), nullable=False)
        batch.create_unique_constraint("uq_visits_challenge_hash", ["challenge_hash"])
        if dialect != "sqlite":
            batch.drop_constraint("fk_visits_voided_by_staff_id", type_="foreignkey")
        batch.drop_column("void_reason")
        batch.drop_column("voided_by_staff_id")
        batch.drop_column("voided_at")
        batch.drop_column("stamped_at")
        batch.drop_column("distance_meters")
        batch.drop_column("accuracy_meters")
        batch.drop_column("longitude")
        batch.drop_column("latitude")
        batch.create_check_constraint("ck_visit_source", "source IN ('daily_qr','staff_scan')")
        batch.create_check_constraint("ck_visit_status", "status IN ('pending','approved','rejected','expired')")
        batch.create_index("ix_visits_expires_at", ["expires_at"])
        batch.create_index(
            "ix_visit_customer_salon_status_approved",
            ["customer_id", "salon_id", "status", "approved_at"],
        )

    with op.batch_alter_table("salons") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_salons_geofence_radius", type_="check")
        batch.drop_column("geofence_radius_meters")
        batch.drop_column("longitude")
        batch.drop_column("latitude")
        batch.add_column(sa.Column("pending_session_seconds", sa.Integer(), nullable=False, server_default="60"))
        batch.add_column(sa.Column("require_pending_checkin", sa.Boolean(), nullable=False, server_default=sa.false()))
        if dialect != "sqlite":
            batch.create_check_constraint(
                "ck_salons_pending_ttl",
                "pending_session_seconds >= 15 AND pending_session_seconds <= 600",
            )
