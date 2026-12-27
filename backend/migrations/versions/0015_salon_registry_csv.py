"""Add host-only salon_registry_exports CSV table and strict SECURITY DEFINER helpers.

Revision ID: 0015_salon_registry_csv
Revises: 0014_referrals_and_review_clicks
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0015_salon_registry_csv"
down_revision = "0014_referrals_and_review_clicks"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        bind.execute(
            sa.text(
                """
                CREATE TABLE IF NOT EXISTS salon_registry_exports (
                    id VARCHAR(32) PRIMARY KEY,
                    filename VARCHAR(120) NOT NULL DEFAULT 'registered_salons.csv',
                    csv_content TEXT NOT NULL,
                    row_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        # Lock down direct table access: RLS enabled + forced with NO permissive policy.
        # Only SECURITY DEFINER functions below may rebuild or read (platform_admin only).
        bind.execute(sa.text("ALTER TABLE salon_registry_exports ENABLE ROW LEVEL SECURITY"))
        bind.execute(sa.text("ALTER TABLE salon_registry_exports FORCE ROW LEVEL SECURITY"))
        bind.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION lf_csv_cell(p_val text)
                RETURNS text
                LANGUAGE plpgsql IMMUTABLE
                SET search_path = pg_catalog, public AS $$
                DECLARE
                  v text := COALESCE(p_val, '');
                  v_first text;
                BEGIN
                  IF v <> '' THEN
                    v_first := left(v, 1);
                    IF v_first IN ('=', '+', '-', '@', chr(9), chr(13)) THEN
                      v := '''' || v;
                    END IF;
                  END IF;
                  IF v ~ '[,"\r\n]' THEN
                    RETURN '"' || replace(v, '"', '""') || '"';
                  END IF;
                  RETURN v;
                END;
                $$;
                """
            )
        )
        bind.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION lf_refresh_salon_registry_csv()
                RETURNS integer
                LANGUAGE plpgsql SECURITY DEFINER
                SET search_path = pg_catalog, public AS $$
                DECLARE
                  v_header text := 'salon_id,salon_code,salon_name,salon_email,email_verified,owner_name,owner_email,address,timezone,latitude,longitude,geofence_radius_meters,is_active,created_at,updated_at';
                  v_body text;
                  v_count integer;
                BEGIN
                  SELECT
                    count(*)::integer,
                    COALESCE(string_agg(line, E'\n' ORDER BY sort_ts DESC), '')
                  INTO v_count, v_body
                  FROM (
                    SELECT
                      sal.created_at AS sort_ts,
                      concat_ws(
                        ',',
                        lf_csv_cell(sal.id::text),
                        lf_csv_cell(
                          'SLN-' || (
                            (
                              (get_byte(sha256(convert_to('lf-salon:' || lower(sal.id::text), 'UTF8')), 0)::bigint * 16777216)
                              + (get_byte(sha256(convert_to('lf-salon:' || lower(sal.id::text), 'UTF8')), 1)::bigint * 65536)
                              + (get_byte(sha256(convert_to('lf-salon:' || lower(sal.id::text), 'UTF8')), 2)::bigint * 256)
                              + get_byte(sha256(convert_to('lf-salon:' || lower(sal.id::text), 'UTF8')), 3)::bigint
                            ) % 900000 + 100000
                          )::text
                        ),
                        lf_csv_cell(sal.name),
                        lf_csv_cell(COALESCE(sal.email, '')),
                        lf_csv_cell(CASE WHEN sal.email_verified_at IS NOT NULL THEN 'true' ELSE 'false' END),
                        lf_csv_cell(COALESCE(ow.full_name, '')),
                        lf_csv_cell(COALESCE(ow.email, '')),
                        lf_csv_cell(COALESCE(sal.address, '')),
                        lf_csv_cell(sal.timezone),
                        lf_csv_cell(CASE WHEN sal.latitude IS NOT NULL THEN to_char(sal.latitude, 'FM9990.000000') ELSE '' END),
                        lf_csv_cell(CASE WHEN sal.longitude IS NOT NULL THEN to_char(sal.longitude, 'FM9990.000000') ELSE '' END),
                        lf_csv_cell(sal.geofence_radius_meters::text),
                        lf_csv_cell(CASE WHEN sal.is_active THEN 'true' ELSE 'false' END),
                        lf_csv_cell(to_char(sal.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')),
                        lf_csv_cell(to_char(sal.updated_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'))
                      ) AS line
                    FROM public.salons sal
                    LEFT JOIN LATERAL (
                      SELECT st.full_name, st.email
                      FROM public.staff st
                      WHERE st.salon_id = sal.id AND st.role = 'owner' AND st.is_active = true
                      ORDER BY st.created_at ASC
                      LIMIT 1
                    ) ow ON true
                  ) rows;

                  INSERT INTO public.salon_registry_exports (id, filename, csv_content, row_count, updated_at)
                  VALUES (
                    'registered_salons',
                    'registered_salons.csv',
                    CASE WHEN v_body = '' THEN v_header || E'\n' ELSE v_header || E'\n' || v_body || E'\n' END,
                    v_count,
                    now()
                  )
                  ON CONFLICT (id) DO UPDATE SET
                    filename = EXCLUDED.filename,
                    csv_content = EXCLUDED.csv_content,
                    row_count = EXCLUDED.row_count,
                    updated_at = EXCLUDED.updated_at;

                  RETURN v_count;
                END;
                $$;
                """
            )
        )
        bind.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION lf_get_salon_registry_csv(p_admin_id uuid)
                RETURNS TABLE (
                  filename varchar,
                  csv_content text,
                  row_count integer,
                  updated_at timestamptz
                )
                LANGUAGE plpgsql SECURITY DEFINER
                SET search_path = pg_catalog, public AS $$
                BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM public.staff s
                    WHERE s.id = p_admin_id AND s.role = 'platform_admin' AND s.is_active = true
                  ) THEN
                    RETURN;
                  END IF;
                  IF NOT EXISTS (
                    SELECT 1 FROM public.salon_registry_exports e WHERE e.id = 'registered_salons'
                  ) THEN
                    PERFORM public.lf_refresh_salon_registry_csv();
                  END IF;
                  RETURN QUERY
                  SELECT e.filename, e.csv_content, e.row_count, e.updated_at
                  FROM public.salon_registry_exports e
                  WHERE e.id = 'registered_salons';
                END;
                $$;
                """
            )
        )
        bind.execute(
            sa.text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'loyalty_app') THEN
                        REVOKE ALL ON TABLE salon_registry_exports FROM loyalty_app;
                        GRANT EXECUTE ON FUNCTION lf_refresh_salon_registry_csv() TO loyalty_app;
                        GRANT EXECUTE ON FUNCTION lf_get_salon_registry_csv(uuid) TO loyalty_app;
                    END IF;
                END $$;
                """
            )
        )
        bind.execute(sa.text("SELECT lf_refresh_salon_registry_csv()"))
    else:
        op.create_table(
            "salon_registry_exports",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("filename", sa.String(120), nullable=False, server_default="registered_salons.csv"),
            sa.Column("csv_content", sa.Text(), nullable=False),
            sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade():
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        bind.execute(sa.text("DROP FUNCTION IF EXISTS lf_get_salon_registry_csv(uuid)"))
        bind.execute(sa.text("DROP FUNCTION IF EXISTS lf_refresh_salon_registry_csv()"))
        bind.execute(sa.text("DROP FUNCTION IF EXISTS lf_csv_cell(text)"))
    op.drop_table("salon_registry_exports")
