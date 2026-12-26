"""Provision login password & least-privilege attributes for the NOBYPASSRLS runtime role from env vars.

Runs under MIGRATION_DATABASE_URL during container startup so NO password ever lives in migrations.
"""
import os
import re
import sys
import psycopg
from psycopg import sql


def main() -> int:
    raw_url = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not raw_url or raw_url.startswith("sqlite"):
        return 0
    dsn = re.sub(r"^postgresql\+psycopg://", "postgresql://", raw_url)
    dsn = re.sub(r"^postgres://", "postgresql://", dsn)

    app_user = (os.environ.get("APP_DB_USER") or "loyalty_app").strip()
    app_password = os.environ.get("APP_DB_PASSWORD") or ""
    if not app_password:
        print("APP_DB_PASSWORD is not set; skipping role password update.", file=sys.stderr)
        return 0
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", app_user):
        raise ValueError(f"Invalid APP_DB_USER identifier: {app_user!r}")

    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            caller_super = bool(cur.fetchone()[0])
            cur.execute(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s",
                (app_user,),
            )
            existing = cur.fetchone()
            if existing is None:
                if caller_super:
                    stmt = "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {}"
                else:
                    stmt = "CREATE ROLE {} LOGIN NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD {}"
                cur.execute(sql.SQL(stmt).format(sql.Identifier(app_user), sql.Literal(app_password)))
            else:
                app_super, app_bypass = bool(existing[0]), bool(existing[1])
                if caller_super:
                    stmt = "ALTER ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {}"
                else:
                    if app_super or app_bypass:
                        raise RuntimeError(
                            f"Refusing to use '{app_user}': must not be superuser or BYPASSRLS "
                            f"(rolsuper={app_super}, rolbypassrls={app_bypass})."
                        )
                    stmt = "ALTER ROLE {} LOGIN NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD {}"
                cur.execute(sql.SQL(stmt).format(sql.Identifier(app_user), sql.Literal(app_password)))
    print(f"[loyaltyflow] Ensured NOBYPASSRLS role '{app_user}' with LOGIN.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
