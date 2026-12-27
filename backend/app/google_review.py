"""Validation, schema-safe persistence, and one-time 1/4-badge review rewards for Google reviews."""
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from .db_types import GUID, UTCDateTime
from .extensions import db

REVIEW_REWARD_STAMPS = 1  # 1/4 part of a 4-visit badge milestone

_GOOGLE_HOST_RE = re.compile(
    r"^(?:g\.page|maps\.app\.goo\.gl|goo\.gl|(?:(?:www|maps|search)\.)?google\.[a-z]{2,}(?:\.[a-z]{2})?)$",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def validate_google_review_url(raw: str | None) -> tuple[str | None, str | None]:
    """Validate an optional owner-supplied Google review URL.

    Returns (normalized_url_or_none, error_message_or_none).
    """
    value = str(raw or "").strip()
    if not value:
        return None, None
    if len(value) > 500:
        return None, "Google review link must be 500 characters or fewer"
    parsed = urlparse(value)
    if parsed.scheme != "https":
        return None, "Google review link must start with https://"
    if parsed.username or parsed.password:
        return None, "Google review link must not contain credentials"
    host = (parsed.hostname or "").lower()
    if not host or not _GOOGLE_HOST_RE.match(host):
        return None, "Enter a valid Google review or Google Maps link (e.g. https://g.page/r/.../review)"
    return value, None


def has_google_review_column() -> bool:
    """Check whether migration 0011 has added salons.google_review_url without crashing older DBs."""
    try:
        bind = db.session.get_bind()
        if bind.dialect.name == "postgresql":
            row = db.session.execute(
                sa.text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'salons' AND column_name = 'google_review_url' LIMIT 1"
                )
            ).first()
            return bool(row)
        rows = db.session.execute(sa.text("PRAGMA table_info(salons)")).all()
        return any(r[1] == "google_review_url" for r in rows)
    except Exception:
        return False


def has_google_reviews_table() -> bool:
    """Check whether migration 0012 has created salon_google_reviews without crashing older DBs."""
    try:
        bind = db.session.get_bind()
        if bind.dialect.name == "postgresql":
            row = db.session.execute(
                sa.text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'salon_google_reviews' LIMIT 1"
                )
            ).first()
            return bool(row)
        row = db.session.execute(
            sa.text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='salon_google_reviews' LIMIT 1")
        ).first()
        return bool(row)
    except Exception:
        return False


def get_salon_google_review_url(salon_id) -> str | None:
    if not salon_id or not has_google_review_column():
        return None
    stmt = sa.text("SELECT google_review_url FROM salons WHERE id = :id").bindparams(
        sa.bindparam("id", type_=GUID())
    )
    val = db.session.execute(stmt, {"id": salon_id}).scalar()
    return str(val).strip() if val else None


def set_salon_google_review_url(salon_id, url: str | None) -> bool:
    """Persist validated URL respecting RLS. Returns False if schema migration 0011 is not applied."""
    if not has_google_review_column():
        return False
    stmt = sa.text("UPDATE salons SET google_review_url = :url WHERE id = :id").bindparams(
        sa.bindparam("id", type_=GUID())
    )
    db.session.execute(stmt, {"url": url, "id": salon_id})
    return True


def _iso(val) -> str | None:
    if val is None:
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def get_customer_review_record(salon_id, customer_id) -> dict | None:
    if not salon_id or not customer_id or not has_google_reviews_table():
        return None
    stmt = sa.text(
        "SELECT id, reviewer_name, status, stamps_awarded, submitted_at, reviewed_at "
        "FROM salon_google_reviews WHERE salon_id = :sid AND customer_id = :cid LIMIT 1"
    ).bindparams(
        sa.bindparam("sid", type_=GUID()),
        sa.bindparam("cid", type_=GUID()),
    )
    row = db.session.execute(stmt, {"sid": salon_id, "cid": customer_id}).mappings().first()
    if not row:
        return None
    return {
        "id": str(row["id"]),
        "reviewer_name": row["reviewer_name"],
        "status": row["status"],
        "stamps_awarded": int(row["stamps_awarded"] or 0),
        "submitted_at": _iso(row["submitted_at"]),
        "reviewed_at": _iso(row["reviewed_at"]),
    }


def resolve_customer_review_info(salon, customer_id=None) -> dict:
    """Return owner-configured Google review info and customer's one-time review state.

    Only exposes google_review_url when the salon owner has configured a direct review link.
    """
    if not salon:
        return {
            "google_review_url": None,
            "google_review_direct": False,
            "google_review_status": None,
            "google_review_supported": False,
            "google_review_stamps_awarded": 0,
        }
    direct = get_salon_google_review_url(salon.id)
    supported = has_google_reviews_table()
    rec = get_customer_review_record(salon.id, customer_id) if (customer_id and supported) else None
    return {
        "google_review_url": direct or None,
        "google_review_direct": bool(direct),
        "google_review_status": rec["status"] if rec else None,
        "google_review_supported": supported,
        "google_review_stamps_awarded": rec["stamps_awarded"] if rec else 0,
    }


def submit_google_review_claim(*, salon_id, customer_id, reviewer_name: str) -> tuple[dict | None, str | None, int]:
    """Create a one-time pending review claim for (salon_id, customer_id)."""
    if not has_google_reviews_table():
        return None, "Database migration 0012 is required before submitting review claims.", 409
    clean_name = " ".join(str(reviewer_name or "").split()).strip()
    if not 2 <= len(clean_name) <= 120:
        return None, "Enter the name shown on your Google review (2-120 characters).", 400
    if not get_salon_google_review_url(salon_id):
        return None, "This salon has not configured a Google review link yet.", 400
    if get_customer_review_record(salon_id, customer_id) is not None:
        return None, "You have already submitted a Google review for this salon.", 409

    now = _utcnow()
    review_id = uuid.uuid4()
    stmt = sa.text(
        "INSERT INTO salon_google_reviews (id, salon_id, customer_id, reviewer_name, status, stamps_awarded, submitted_at) "
        "VALUES (:id, :sid, :cid, :name, 'pending', 0, :now)"
    ).bindparams(
        sa.bindparam("id", type_=GUID()),
        sa.bindparam("sid", type_=GUID()),
        sa.bindparam("cid", type_=GUID()),
        sa.bindparam("now", type_=UTCDateTime()),
    )
    try:
        db.session.execute(stmt, {"id": review_id, "sid": salon_id, "cid": customer_id, "name": clean_name, "now": now})
        from .models import AuditLog

        db.session.add(
            AuditLog(
                salon_id=salon_id,
                actor_type="customer",
                event_type="review.claimed",
                entity_type="salon_google_review",
                entity_id=review_id,
                metadata_json={"customer_id": str(customer_id), "reviewer_name": clean_name},
                created_at=now,
            )
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return None, "You have already submitted a Google review for this salon.", 409

    return (
        {
            "id": str(review_id),
            "reviewer_name": clean_name,
            "status": "pending",
            "stamps_awarded": 0,
            "submitted_at": now.isoformat(),
        },
        None,
        201,
    )


def list_salon_reviews(salon_id) -> list[dict]:
    if not salon_id or not has_google_reviews_table():
        return []
    stmt = sa.text(
        "SELECT r.id, r.customer_id, r.reviewer_name, r.status, r.stamps_awarded, r.submitted_at, r.reviewed_at, "
        "c.display_name, c.member_code, c.loyalty_badge "
        "FROM salon_google_reviews r "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE r.salon_id = :sid "
        "ORDER BY CASE r.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, r.submitted_at DESC "
        "LIMIT 100"
    ).bindparams(sa.bindparam("sid", type_=GUID()))
    rows = db.session.execute(stmt, {"sid": salon_id}).mappings().all()
    return [
        {
            "id": str(row["id"]),
            "customer_id": str(row["customer_id"]),
            "customer_name": row["display_name"],
            "member_code": row["member_code"],
            "loyalty_badge": row["loyalty_badge"],
            "reviewer_name": row["reviewer_name"],
            "status": row["status"],
            "stamps_awarded": int(row["stamps_awarded"] or 0),
            "submitted_at": _iso(row["submitted_at"]),
            "reviewed_at": _iso(row["reviewed_at"]),
        }
        for row in rows
    ]


def decide_google_review_claim(*, salon_id, review_id, staff_id, approve: bool) -> tuple[dict | None, str | None, int]:
    """Owner/manager approves (awarding +1 stamp = 1/4 badge) or rejects a pending review claim."""
    if not has_google_reviews_table():
        return None, "Database migration 0012 is required before managing review claims.", 409

    from .loyalty_service import _apply_stamps, sync_customer_badges
    from .models import AuditLog, Customer, LoyaltyProgram, Salon

    bind = db.session.get_bind()
    for_update = " FOR UPDATE" if bind.dialect.name == "postgresql" else ""
    sel = sa.text(
        f"SELECT id, salon_id, customer_id, reviewer_name, status, stamps_awarded "
        f"FROM salon_google_reviews WHERE id = :rid AND salon_id = :sid{for_update}"
    ).bindparams(
        sa.bindparam("rid", type_=GUID()),
        sa.bindparam("sid", type_=GUID()),
    )
    row = db.session.execute(sel, {"rid": review_id, "sid": salon_id}).mappings().first()
    if not row:
        return None, "Review claim not found", 404
    if row["status"] != "pending":
        return None, f"Review claim has already been {row['status']}.", 409

    now = _utcnow()
    new_status = "approved" if approve else "rejected"
    awarded = REVIEW_REWARD_STAMPS if approve else 0

    upd = sa.text(
        "UPDATE salon_google_reviews "
        "SET status = :status, stamps_awarded = :awarded, reviewed_at = :now, reviewed_by_staff_id = :staff_id "
        "WHERE id = :rid AND salon_id = :sid AND status = 'pending'"
    ).bindparams(
        sa.bindparam("now", type_=UTCDateTime()),
        sa.bindparam("staff_id", type_=GUID()),
        sa.bindparam("rid", type_=GUID()),
        sa.bindparam("sid", type_=GUID()),
    )
    res = db.session.execute(
        upd,
        {"status": new_status, "awarded": awarded, "now": now, "staff_id": staff_id, "rid": review_id, "sid": salon_id},
    )
    if res.rowcount != 1:
        db.session.rollback()
        return None, "Review claim was already processed.", 409

    customer = Customer.query.filter_by(id=row["customer_id"], salon_id=salon_id).first()
    newly_unlocked_badges: list[str] = []
    if approve and customer:
        salon = db.session.get(Salon, salon_id)
        program = LoyaltyProgram.query.filter_by(salon_id=salon_id, is_active=True).first()
        if salon and program:
            _unlocked, _prev, _upgraded, _badge_info, newly_unlocked_badges = _apply_stamps(
                salon=salon,
                customer=customer,
                program=program,
                visit_id=None,
                delta=REVIEW_REWARD_STAMPS,
                entry_type="adjustment",
                source_type="manual",
                now=now,
                metadata={
                    "source": "google_review",
                    "review_id": str(review_id),
                    "badge_fraction": "1/4",
                    "reviewer_name": row["reviewer_name"],
                },
            )
        else:
            customer.stamps_balance = int(customer.stamps_balance or 0) + REVIEW_REWARD_STAMPS
            customer.lifetime_stamps = int(customer.lifetime_stamps or 0) + REVIEW_REWARD_STAMPS
            newly_unlocked_badges = sync_customer_badges(
                customer=customer,
                salon_id=salon_id,
                source_visit_id=None,
                now=now,
            )

    db.session.add(
        AuditLog(
            salon_id=salon_id,
            actor_staff_id=staff_id,
            actor_type="staff",
            event_type="review.approved" if approve else "review.rejected",
            entity_type="salon_google_review",
            entity_id=review_id,
            metadata_json={
                "customer_id": str(row["customer_id"]),
                "reviewer_name": row["reviewer_name"],
                "stamps_awarded": awarded,
                "badge_fraction": "1/4" if approve else None,
                "newly_unlocked_badges": newly_unlocked_badges,
            },
            created_at=now,
        )
    )
    db.session.commit()

    return (
        {
            "id": str(review_id),
            "status": new_status,
            "stamps_awarded": awarded,
            "reviewed_at": now.isoformat(),
            "newly_unlocked_badges": newly_unlocked_badges,
        },
        None,
        200,
    )
