"""Host-only registered salon CSV registry persisted inside PostgreSQL (never secrets/passwords)."""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from .extensions import db
from .models import Salon, SalonRegistryExport, Staff
from .security import format_salon_code

REGISTRY_EXPORT_ID = "registered_salons"
REGISTRY_FILENAME = "registered_salons.csv"
CSV_HEADERS = [
    "salon_id",
    "salon_code",
    "salon_name",
    "salon_email",
    "email_verified",
    "owner_name",
    "owner_email",
    "address",
    "timezone",
    "latitude",
    "longitude",
    "geofence_radius_meters",
    "is_active",
    "created_at",
    "updated_at",
]


def _is_pg() -> bool:
    return db.engine.dialect.name == "postgresql"


def _csv_cell(value) -> str:
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _build_sqlite_csv() -> tuple[str, int]:
    salons = Salon.query.order_by(Salon.created_at.desc()).all()
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_HEADERS)
    for sal in salons:
        owner = (
            Staff.query.filter_by(salon_id=sal.id, role="owner", is_active=True)
            .order_by(Staff.created_at.asc())
            .first()
        )
        writer.writerow(
            [
                _csv_cell(sal.id),
                _csv_cell(format_salon_code(sal.id)),
                _csv_cell(sal.name),
                _csv_cell(sal.email or ""),
                _csv_cell("true" if sal.email_verified_at else "false"),
                _csv_cell(owner.full_name if owner else ""),
                _csv_cell(owner.email if owner else ""),
                _csv_cell(sal.address or ""),
                _csv_cell(sal.timezone),
                _csv_cell(f"{sal.latitude:.6f}" if sal.latitude is not None else ""),
                _csv_cell(f"{sal.longitude:.6f}" if sal.longitude is not None else ""),
                _csv_cell(sal.geofence_radius_meters),
                _csv_cell("true" if sal.is_active else "false"),
                _csv_cell(sal.created_at.isoformat() if sal.created_at else ""),
                _csv_cell(sal.updated_at.isoformat() if sal.updated_at else ""),
            ]
        )
    return buf.getvalue(), len(salons)


def refresh_salon_registry_csv() -> int:
    """Rebuild and persist the host-only salon registry CSV in the database.

    Returns only the integer row count so callers in non-admin flows never read
    other salons' data.
    """
    if _is_pg():
        cnt = db.session.execute(text("SELECT lf_refresh_salon_registry_csv()")).scalar()
        db.session.commit()
        return int(cnt or 0)
    csv_text, count = _build_sqlite_csv()
    now = datetime.now(timezone.utc)
    row = db.session.get(SalonRegistryExport, REGISTRY_EXPORT_ID)
    if row is None:
        row = SalonRegistryExport(
            id=REGISTRY_EXPORT_ID,
            filename=REGISTRY_FILENAME,
            csv_content=csv_text,
            row_count=count,
            updated_at=now,
        )
        db.session.add(row)
    else:
        row.filename = REGISTRY_FILENAME
        row.csv_content = csv_text
        row.row_count = count
        row.updated_at = now
    db.session.commit()
    return count


def get_salon_registry_csv(admin_id: uuid.UUID, *, refresh: bool = False) -> dict | None:
    """Return the persisted CSV snapshot strictly for an active platform_admin."""
    if _is_pg():
        if refresh:
            db.session.execute(text("SELECT lf_refresh_salon_registry_csv()"))
            db.session.commit()
        row = db.session.execute(
            text(
                "SELECT filename, csv_content, row_count, updated_at "
                "FROM lf_get_salon_registry_csv(:aid)"
            ),
            {"aid": admin_id},
        ).mappings().first()
        if not row:
            return None
        return {
            "filename": row["filename"],
            "csv_content": row["csv_content"],
            "row_count": int(row["row_count"]),
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }
    admin = db.session.get(Staff, admin_id)
    if not admin or admin.role != "platform_admin" or not admin.is_active:
        return None
    if refresh or db.session.get(SalonRegistryExport, REGISTRY_EXPORT_ID) is None:
        refresh_salon_registry_csv()
    row = db.session.get(SalonRegistryExport, REGISTRY_EXPORT_ID)
    if not row:
        return None
    return {
        "filename": row.filename,
        "csv_content": row.csv_content,
        "row_count": int(row.row_count),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
