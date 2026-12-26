"""Salon service menu."""
import sqlalchemy as sa
from alembic import op
from app.db_types import GUID

revision = "0005_salon_services"
down_revision = "0004_scan_to_stamp_geo"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if sa.inspect(bind).has_table("salon_services"):
        return
    op.create_table(
        "salon_services",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("category", sa.String(40), nullable=False),
        sa.Column("audience", sa.String(8), nullable=False, server_default="unisex"),
        sa.Column("duration_minutes", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("price_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="INR"),
        sa.Column("reminder_days", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_featured", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("salon_id", "name", name="uq_salon_service_name"),
        sa.CheckConstraint("audience IN ('unisex','women','men')", name="ck_service_audience"),
        sa.CheckConstraint("price_minor >= 0", name="ck_service_price"),
        sa.CheckConstraint("duration_minutes BETWEEN 5 AND 720", name="ck_service_duration"),
    )
    op.create_index("ix_salon_services_salon_id", "salon_services", ["salon_id"])


def downgrade():
    op.drop_table("salon_services")
