"""Menu photos, salon updates, service reminder fields, and SMS opt-in/channel support.

Revision ID: 0006_menu_photos_reminders_sms
Revises: 0005_salon_services
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op
from app.db_types import GUID, UTCDateTime

revision = "0006_menu_photos_reminders_sms"
down_revision = "0005_salon_services"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name
    insp = sa.inspect(bind)

    if not insp.has_table("salon_menu_photos"):
        op.create_table(
            "salon_menu_photos",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("content_type", sa.String(32), nullable=False, server_default="image/jpeg"),
            sa.Column("image_data", sa.LargeBinary(), nullable=False),
            sa.Column("extractor", sa.String(24), nullable=False, server_default="none"),
            sa.Column("extracted_text", sa.Text(), nullable=True),
            sa.Column("show_on_menu", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("uploaded_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", UTCDateTime(), nullable=False),
        )
        op.create_index("ix_salon_menu_photos_salon_id", "salon_menu_photos", ["salon_id"])

    if not insp.has_table("salon_updates"):
        op.create_table(
            "salon_updates",
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("salon_id", GUID(), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("title", sa.String(120), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("send_email", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("send_sms", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_by_staff_id", GUID(), sa.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", UTCDateTime(), nullable=False),
        )
        op.create_index("ix_salon_updates_salon_id", "salon_updates", ["salon_id"])
        op.create_index("ix_salon_updates_created_at", "salon_updates", ["created_at"])

    with op.batch_alter_table("salons") as batch:
        batch.add_column(sa.Column("service_reminders_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("sms_reminders_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))

    with op.batch_alter_table("customer_profiles") as batch:
        batch.add_column(sa.Column("sms_ok", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("preferred_service_id", GUID(), nullable=True))
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_customer_profiles_preferred_service",
                "salon_services",
                ["preferred_service_id"],
                ["id"],
                ondelete="SET NULL",
            )

    with op.batch_alter_table("customer_auth_codes") as batch:
        batch.add_column(sa.Column("pending_sms_ok", sa.Boolean(), nullable=False, server_default=sa.false()))

    with op.batch_alter_table("visits") as batch:
        batch.add_column(sa.Column("service_id", GUID(), nullable=True))
        if dialect != "sqlite":
            batch.create_foreign_key(
                "fk_visits_service_id",
                "salon_services",
                ["service_id"],
                ["id"],
                ondelete="SET NULL",
            )

    with op.batch_alter_table("messages") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_messages_kind", type_="check")
        batch.alter_column("kind", existing_type=sa.String(16), type_=sa.String(24), nullable=False)
        batch.alter_column("key", existing_type=sa.String(64), type_=sa.String(96), nullable=False)
        batch.add_column(sa.Column("channel", sa.String(8), nullable=False, server_default="email"))
        if dialect != "sqlite":
            batch.create_check_constraint(
                "ck_messages_kind",
                "kind IN ('birthday','winback','service_reminder','salon_update')",
            )
            batch.create_check_constraint("ck_messages_channel", "channel IN ('email','sms')")


def downgrade():
    bind = op.get_bind()
    dialect = bind.dialect.name

    # Remove rows using kinds introduced in 0006 before restoring the narrower check constraint.
    bind.execute(sa.text("DELETE FROM messages WHERE kind NOT IN ('birthday','winback')"))

    with op.batch_alter_table("messages") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("ck_messages_channel", type_="check")
            batch.drop_constraint("ck_messages_kind", type_="check")
        batch.drop_column("channel")
        batch.alter_column("key", existing_type=sa.String(96), type_=sa.String(64), nullable=False)
        batch.alter_column("kind", existing_type=sa.String(24), type_=sa.String(16), nullable=False)
        if dialect != "sqlite":
            batch.create_check_constraint("ck_messages_kind", "kind IN ('birthday','winback')")

    with op.batch_alter_table("visits") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_visits_service_id", type_="foreignkey")
        batch.drop_column("service_id")

    with op.batch_alter_table("customer_auth_codes") as batch:
        batch.drop_column("pending_sms_ok")

    with op.batch_alter_table("customer_profiles") as batch:
        if dialect != "sqlite":
            batch.drop_constraint("fk_customer_profiles_preferred_service", type_="foreignkey")
        batch.drop_column("preferred_service_id")
        batch.drop_column("sms_ok")

    with op.batch_alter_table("salons") as batch:
        batch.drop_column("sms_reminders_enabled")
        batch.drop_column("service_reminders_enabled")

    op.drop_table("salon_updates")
    op.drop_table("salon_menu_photos")
