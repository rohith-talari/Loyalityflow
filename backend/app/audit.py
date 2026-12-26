"""Immutable audit event helper with request correlation and secret scrubbing."""
from flask import g, has_request_context
from .extensions import db
from .logging_utils import redact
from .models import AuditLog


def record_audit(
    event_type: str,
    *,
    salon_id=None,
    actor_staff_id=None,
    actor_type: str = "system",
    entity_type: str | None = None,
    entity_id=None,
    metadata: dict | None = None,
) -> AuditLog:
    req_id = getattr(g, "request_id", None) if has_request_context() else None
    safe_meta = redact(metadata or {})
    if salon_id is None and db.engine.dialect.name == "postgresql":
        from .db_rls import insert_system_audit

        insert_system_audit(
            actor_staff_id=actor_staff_id,
            actor_type=actor_type,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=req_id,
            metadata=safe_meta,
        )
        return None
    entry = AuditLog(
        salon_id=salon_id,
        actor_staff_id=actor_staff_id,
        actor_type=actor_type,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=req_id,
        metadata_json=safe_meta,
    )
    db.session.add(entry)
    return entry
