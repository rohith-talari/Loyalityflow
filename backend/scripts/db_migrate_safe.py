"""Deliberate safe migration helper: requires backup confirmation, runs additive migrations, then verifies RLS."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from db_verify import verify_database


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe additive Alembic migration runner with post-check.")
    parser.add_argument("--confirm-backup", action="store_true", help="Confirm a verified backup was taken first")
    parser.add_argument("--revision", default="head", help="Target Alembic revision (default: head)")
    args = parser.parse_args()

    if not args.confirm_backup:
        print("REFUSED: Take a verified backup first, then pass --confirm-backup.", file=sys.stderr)
        return 2

    mig_url = (os.environ.get("MIGRATION_DATABASE_URL") or "").strip()
    if not mig_url:
        print("ERROR: MIGRATION_DATABASE_URL is required.", file=sys.stderr)
        return 2

    env = dict(os.environ)
    env["DATABASE_URL"] = mig_url
    env["_MIGRATION_MODE"] = "1"
    backend_dir = Path(__file__).resolve().parent.parent

    before = verify_database(mig_url)
    print(json.dumps({"stage": "before", "alembic_version": before["alembic_version"], "tables": len(before["table_counts"])}))

    res = subprocess.run([sys.executable, "-m", "flask", "--app", "migrate:app", "db", "upgrade", args.revision], cwd=backend_dir, env=env)
    if res.returncode != 0:
        print("ERROR: migration failed; restore from backup or inspect logs before retrying.", file=sys.stderr)
        return res.returncode

    after = verify_database(mig_url)
    print(json.dumps({"stage": "after", "alembic_version": after["alembic_version"], "missing_rls": after["missing_rls_tables"]}))
    if after["missing_rls_tables"]:
        print("WARNING: tables missing RLS detected!", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
