"""Validation, safe fallback URLs, and schema-safe persistence for per-salon Google Review links."""
import re
from urllib.parse import quote_plus, urlparse
import sqlalchemy as sa
from .db_types import GUID
from .extensions import db

_GOOGLE_HOST_RE = re.compile(
    r"^(?:g\.page|maps\.app\.goo\.gl|goo\.gl|(?:(?:www|maps|search)\.)?google\.[a-z]{2,}(?:\.[a-z]{2})?)$",
    re.IGNORECASE,
)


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


def fallback_google_review_url(salon_name: str | None, salon_address: str | None = None) -> str | None:
    """Build a safe Google Maps search link for the visited salon when no direct review URL is saved."""
    parts = [p.strip() for p in (salon_name or "", salon_address or "") if p and p.strip()]
    if not parts:
        return None
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(' '.join(parts))}"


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


def resolve_customer_review_info(salon) -> dict:
    """Return customer-safe review URL + whether it is an owner-configured direct link."""
    if not salon:
        return {"google_review_url": None, "google_review_direct": False}
    direct = get_salon_google_review_url(salon.id)
    if direct:
        return {"google_review_url": direct, "google_review_direct": True}
    fallback = fallback_google_review_url(salon.name, salon.address)
    return {"google_review_url": fallback, "google_review_direct": False}
