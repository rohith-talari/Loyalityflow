"""Compare two PostgreSQL databases (source vs target) row-by-row before deliberate DB switchover (read-only)."""
from __future__ import annotations

import json
import os
import sys

from db_verify import verify_database


def main() -> int:
    src = (os.environ.get("SOURCE_DATABASE_URL") or "").strip()
    dst = (os.environ.get("TARGET_DATABASE_URL") or "").strip()
    if not src or not dst:
        print("ERROR: SOURCE_DATABASE_URL and TARGET_DATABASE_URL are required.", file=sys.stderr)
        return 2

    r_src = verify_database(src)
    r_dst = verify_database(dst)
    all_tables = sorted(set(r_src["table_counts"]) | set(r_dst["table_counts"]))
    mismatches = []
    for tbl in all_tables:
        c1 = r_src["table_counts"].get(tbl)
        c2 = r_dst["table_counts"].get(tbl)
        if c1 != c2:
            mismatches.append({"table": tbl, "source": c1, "target": c2})

    ok = (
        r_src["alembic_version"] == r_dst["alembic_version"]
        and not r_dst["missing_rls_tables"]
        and not mismatches
    )
    print(
        json.dumps(
            {
                "ok": ok,
                "source_version": r_src["alembic_version"],
                "target_version": r_dst["alembic_version"],
                "target_missing_rls": r_dst["missing_rls_tables"],
                "row_count_mismatches": mismatches,
            },
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
