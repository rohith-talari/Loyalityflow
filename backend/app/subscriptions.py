"""Salon subscriptions, server-side entitlement checks, owner-only Razorpay Orders billing, and signed webhooks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .auth import require_staff
from .db_rls import tenant_context
from .extensions import db
from .models import (
    RazorpayWebhookEvent,
    Salon,
    SalonSubscription,
    SubscriptionEvent,
    SubscriptionPayment,
    utcnow,
)
from .rate_limit import rate_limit

subscriptions = Blueprint("subscriptions", __name__)


def _is_pg() -> bool:
    return db.engine.dialect.name == "postgresql"


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def pricing_config() -> dict:
    cfg = current_app.config
    return {
        "amount_paise": int(cfg.get("PREMIUM_PRICE_PAISE", 49900)),
        "currency": "INR",
        "period_days": int(cfg.get("PREMIUM_PERIOD_DAYS", 30)),
        "key_id": str(cfg.get("RAZORPAY_KEY_ID") or "").strip(),
        "key_secret": str(cfg.get("RAZORPAY_KEY_SECRET") or "").strip(),
        "webhook_secret": str(cfg.get("RAZORPAY_WEBHOOK_SECRET") or "").strip(),
    }


def razorpay_configured() -> bool:
    p = pricing_config()
    return bool(p["key_id"] and p["key_secret"])


def effective_subscription_status(sub: SalonSubscription | None, now: datetime | None = None) -> str:
    """Compute live status: expired when active subscription passed expires_at."""
    if sub is None:
        return "free"
    if sub.status == "revoked":
        return "revoked"
    if sub.status == "active":
        exp = _as_utc(sub.expires_at)
        ref = _as_utc(now or utcnow())
        if exp is not None and ref is not None and exp <= ref:
            return "expired"
        return "active"
    if sub.status == "expired":
        return "expired"
    return "free"


def is_salon_paused(salon_id, now: datetime | None = None) -> tuple[bool, str]:
    """Return (paused, effective_status).

    Expired or revoked salons pause NEW stamps and email/SMS updates while keeping
    all salon data and customer cards intact. Active (and free) salons stay usable
    for basic stamps; email updates check `email_updates_allowed` separately.
    """
    sub = get_or_init_subscription(salon_id, create_if_missing=False)
    status = effective_subscription_status(sub, now=now)
    return (status in ("expired", "revoked")), status


def is_salon_entitled_for_stamps(salon_id, now: datetime | None = None) -> tuple[bool, str]:
    paused, status = is_salon_paused(salon_id, now=now)
    return (not paused), status


def is_salon_entitled_for_updates(salon_id, now: datetime | None = None) -> tuple[bool, str]:
    paused, status = is_salon_paused(salon_id, now=now)
    return (not paused), status


def get_or_init_subscription(salon_id, *, create_if_missing: bool = True) -> SalonSubscription | None:
    sid = uuid.UUID(str(salon_id))
    with tenant_context(sid):
        sub = db.session.get(SalonSubscription, sid)
        if sub is None and create_if_missing:
            sub = SalonSubscription(
                salon_id=sid,
                plan="free",
                status="free",
                starts_at=None,
                expires_at=None,
            )
            db.session.add(sub)
            db.session.flush()
        return sub


def serialize_subscription(sub: SalonSubscription | None, now: datetime | None = None) -> dict:
    ref = now or utcnow()
    eff = effective_subscription_status(sub, now=ref)
    exp = _as_utc(sub.expires_at) if sub else None
    starts = _as_utc(sub.starts_at) if sub else None
    days_left = 0
    if eff == "active" and exp:
        days_left = max(0, int((exp - _as_utc(ref)).total_seconds() // 86400))
    return {
        "plan": sub.plan if sub else "free",
        "status": eff,
        "raw_status": sub.status if sub else "free",
        "starts_at": starts.isoformat() if starts else None,
        "expires_at": exp.isoformat() if exp else None,
        "days_remaining": days_left,
        "revoked_at": _as_utc(sub.revoked_at).isoformat() if (sub and sub.revoked_at) else None,
        "revoke_reason": sub.revoke_reason if sub else None,
        "paused": eff in ("expired", "revoked"),
    }


def serialize_payment(p: SubscriptionPayment) -> dict:
    return {
        "id": str(p.id),
        "salon_id": str(p.salon_id),
        "razorpay_order_id": p.razorpay_order_id,
        "razorpay_payment_id": p.razorpay_payment_id,
        "razorpay_refund_id": p.razorpay_refund_id,
        "amount_paise": int(p.amount_paise),
        "currency": p.currency,
        "period_days": int(p.period_days),
        "status": p.status,
        "needs_review": bool(p.needs_review),
        "error_code": p.error_code,
        "captured_at": _as_utc(p.captured_at).isoformat() if p.captured_at else None,
        "refunded_at": _as_utc(p.refunded_at).isoformat() if p.refunded_at else None,
        "created_at": _as_utc(p.created_at).isoformat() if p.created_at else None,
    }


def _record_sub_event(
    *,
    salon_id: uuid.UUID,
    event_type: str,
    actor_type: str,
    reason: str | None = None,
    meta: dict | None = None,
    now: datetime | None = None,
) -> None:
    db.session.add(
        SubscriptionEvent(
            id=uuid.uuid4(),
            salon_id=salon_id,
            event_type=event_type,
            actor_type=actor_type,
            reason=(reason or "")[:300] or None,
            metadata_json=meta or {},
            created_at=now or utcnow(),
        )
    )
    try:
        from .audit import record_audit

        mapped_actor = actor_type if actor_type in ("staff", "customer", "system", "webhook") else "system"
        record_audit(
            f"subscription.{event_type}"[:64],
            salon_id=salon_id,
            actor_type=mapped_actor,
            entity_type="salon_subscription",
            entity_id=salon_id,
            metadata={"reason": (reason or "")[:200], **(meta or {})},
        )
    except Exception:
        pass


def apply_verified_payment(
    *,
    order_id: str,
    payment_id: str | None,
    amount_paise: int | None,
    currency: str | None,
    source: str,
    now: datetime | None = None,
) -> tuple[str, SubscriptionPayment | None]:
    """Activate/extend Premium strictly from verified Razorpay server state.

    NEVER auto-restores a `revoked` salon: records payment with `needs_review=True`
    and an audit event instead so the host decides manually.
    """
    ref_now = _as_utc(now or utcnow())
    if _is_pg():
        row = db.session.execute(
            text(
                "SELECT outcome, salon_id FROM lf_webhook_apply_payment("
                ":oid, :pid, :amt, :cur, :src, :now)"
            ),
            {
                "oid": order_id,
                "pid": payment_id,
                "amt": amount_paise,
                "cur": (currency or "INR").upper(),
                "src": source,
                "now": ref_now,
            },
        ).mappings().first()
        if not row:
            return "order_not_found", None
        return str(row["outcome"]), None

    payment = SubscriptionPayment.query.filter_by(razorpay_order_id=order_id).first()
    if not payment:
        return "order_not_found", None
    if payment.status == "refunded":
        return "already_refunded", payment
    if payment.status == "captured" and (not payment_id or payment.razorpay_payment_id == payment_id):
        return "duplicate_ignored", payment
    if amount_paise is not None and int(amount_paise) != int(payment.amount_paise):
        payment.error_code = "amount_mismatch"
        payment.needs_review = True
        _record_sub_event(
            salon_id=payment.salon_id,
            event_type="payment_amount_mismatch",
            actor_type=source,
            reason=f"Expected {payment.amount_paise} got {amount_paise}",
            meta={"order_id": order_id, "payment_id": payment_id},
            now=ref_now,
        )
        return "amount_mismatch", payment
    if currency and currency.upper() != payment.currency.upper():
        payment.error_code = "currency_mismatch"
        payment.needs_review = True
        return "currency_mismatch", payment

    payment.status = "captured"
    if payment_id:
        payment.razorpay_payment_id = payment_id
    payment.error_code = None
    payment.captured_at = ref_now

    sub = get_or_init_subscription(payment.salon_id, create_if_missing=True)
    if sub.status == "revoked":
        payment.needs_review = True
        _record_sub_event(
            salon_id=payment.salon_id,
            event_type="payment_held_revoked",
            actor_type=source,
            reason="Payment captured while salon is revoked; manual host review required.",
            meta={"order_id": order_id, "payment_id": payment_id, "amount_paise": payment.amount_paise},
            now=ref_now,
        )
        return "held_revoked", payment

    base = ref_now
    cur_exp = _as_utc(sub.expires_at)
    if sub.status == "active" and cur_exp and cur_exp > ref_now:
        base = cur_exp
    sub.plan = "premium"
    sub.status = "active"
    if not sub.starts_at:
        sub.starts_at = ref_now
    sub.expires_at = base + timedelta(days=int(payment.period_days))
    sub.updated_at = ref_now
    _record_sub_event(
        salon_id=payment.salon_id,
        event_type="activated_by_payment",
        actor_type=source,
        reason=f"Premium activated/extended by {payment.period_days} day(s).",
        meta={
            "order_id": order_id,
            "payment_id": payment_id,
            "expires_at": sub.expires_at.isoformat(),
        },
        now=ref_now,
    )
    return "activated", payment


def apply_verified_failure(
    *, order_id: str | None, payment_id: str | None, error_code: str | None, now: datetime | None = None
) -> str:
    ref_now = _as_utc(now or utcnow())
    if _is_pg():
        res = db.session.execute(
            text("SELECT lf_webhook_apply_failure(:oid, :pid, :err, :now)"),
            {"oid": order_id, "pid": payment_id, "err": (error_code or "")[:80] or None, "now": ref_now},
        ).scalar()
        return str(res or "ignored")
    if not order_id:
        return "order_not_found"
    payment = SubscriptionPayment.query.filter_by(razorpay_order_id=order_id).first()
    if not payment:
        return "order_not_found"
    # Never overwrite an already captured/refunded order back to failed!
    if payment.status in ("captured", "refunded"):
        return "already_final"
    payment.status = "failed"
    if payment_id and not payment.razorpay_payment_id:
        payment.razorpay_payment_id = payment_id
    payment.error_code = (error_code or "payment_failed")[:80]
    _record_sub_event(
        salon_id=payment.salon_id,
        event_type="payment_failed",
        actor_type="webhook",
        reason=payment.error_code,
        meta={"order_id": order_id, "payment_id": payment_id},
        now=ref_now,
    )
    return "failed_recorded"


def apply_verified_refund(
    *, payment_id: str, refund_id: str, now: datetime | None = None
) -> str:
    ref_now = _as_utc(now or utcnow())
    if _is_pg():
        res = db.session.execute(
            text("SELECT lf_webhook_apply_refund(:pid, :rid, :now)"),
            {"pid": payment_id, "rid": refund_id, "now": ref_now},
        ).scalar()
        return str(res or "ignored")
    payment = SubscriptionPayment.query.filter_by(razorpay_payment_id=payment_id).first()
    if not payment:
        return "payment_not_found"
    if payment.status == "refunded" and payment.razorpay_refund_id == refund_id:
        return "duplicate_ignored"
    payment.status = "refunded"
    payment.razorpay_refund_id = refund_id
    payment.refunded_at = ref_now
    payment.needs_review = True
    _record_sub_event(
        salon_id=payment.salon_id,
        event_type="refund_recorded",
        actor_type="webhook",
        reason=f"Refund {refund_id} processed; flagged for host review.",
        meta={"order_id": payment.razorpay_order_id, "payment_id": payment_id, "refund_id": refund_id},
        now=ref_now,
    )
    return "refunded"


def _razorpay_request(method: str, path: str, body: dict | None = None) -> dict:
    p = pricing_config()
    if not p["key_id"] or not p["key_secret"]:
        raise RuntimeError("Razorpay API credentials are not configured")
    auth_raw = f"{p['key_id']}:{p['key_secret']}".encode("utf-8")
    headers = {
        "Authorization": "Basic " + base64.b64encode(auth_raw).decode("ascii"),
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"https://api.razorpay.com{path}",
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def verify_razorpay_signature(raw_body: bytes, signature: str | None, webhook_secret: str) -> bool:
    if not signature or not webhook_secret:
        return False
    expected = hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def reconcile_pending_orders(*, limit: int = 50, fetcher=None) -> dict:
    """Query Razorpay Orders API for pending/failed orders to recover missed webhooks."""
    p = pricing_config()
    if fetcher is None and not (p["key_id"] and p["key_secret"]):
        return {"checked": 0, "activated": 0, "held_revoked": 0, "skipped": True}
    fn = fetcher or (lambda oid: _razorpay_request("GET", f"/v1/orders/{oid}/payments"))
    if _is_pg():
        rows = db.session.execute(
            text("SELECT razorpay_order_id FROM lf_list_pending_payment_orders(:lim)"),
            {"lim": limit},
        ).all()
        order_ids = [r[0] for r in rows]
    else:
        rows = (
            SubscriptionPayment.query.filter(SubscriptionPayment.status.in_(("created", "failed")))
            .order_by(SubscriptionPayment.created_at.asc())
            .limit(limit)
            .all()
        )
        order_ids = [r.razorpay_order_id for r in rows]

    stats = {"checked": 0, "activated": 0, "held_revoked": 0, "errors": 0, "skipped": False}
    for oid in order_ids:
        stats["checked"] += 1
        try:
            payload = fn(oid)
            items = payload.get("items") if isinstance(payload, dict) else []
            for item in items or []:
                if str(item.get("status") or "").lower() == "captured":
                    outcome, _ = apply_verified_payment(
                        order_id=oid,
                        payment_id=str(item.get("id") or "") or None,
                        amount_paise=item.get("amount"),
                        currency=item.get("currency"),
                        source="reconcile",
                    )
                    if outcome == "activated":
                        stats["activated"] += 1
                    elif outcome == "held_revoked":
                        stats["held_revoked"] += 1
                    db.session.commit()
                    break
        except Exception:
            db.session.rollback()
            stats["errors"] += 1
    return stats


# ---------- Owner-ONLY Billing Routes (NEVER accessible to customers or staff) ----------

@subscriptions.get("/api/salons/<salon_id>/billing")
def owner_billing_overview(salon_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return jsonify({"error": "Only the salon owner can access billing and subscriptions."}), 403
    sid = uuid.UUID(str(salon_id))
    salon = db.session.get(Salon, sid)
    if not salon:
        return jsonify({"error": "Salon not found"}), 404
    sub = get_or_init_subscription(sid, create_if_missing=True)
    db.session.commit()
    payments = (
        SubscriptionPayment.query.filter_by(salon_id=sid)
        .order_by(SubscriptionPayment.created_at.desc())
        .limit(25)
        .all()
    )
    p = pricing_config()
    return jsonify(
        {
            "salon": {"id": str(salon.id), "name": salon.name},
            "subscription": serialize_subscription(sub),
            "pricing": {
                "plan": "premium",
                "amount_paise": p["amount_paise"],
                "currency": p["currency"],
                "period_days": p["period_days"],
            },
            "razorpay_configured": bool(p["key_id"] and p["key_secret"]),
            "razorpay_key_id": p["key_id"] if (p["key_id"] and p["key_secret"]) else None,
            "payments": [serialize_payment(x) for x in payments],
        }
    )


@subscriptions.get("/api/salons/<salon_id>/billing/status")
def owner_billing_status(salon_id):
    """Read-only polling endpoint after Checkout; NEVER activates Premium from the browser."""
    owner = require_staff(salon_id, "owner")
    if not owner:
        return jsonify({"error": "Only the salon owner can check billing status."}), 403
    sid = uuid.UUID(str(salon_id))
    sub = get_or_init_subscription(sid, create_if_missing=False)
    order_id = str(request.args.get("order_id") or "").strip()
    order_status = None
    if order_id:
        pay = SubscriptionPayment.query.filter_by(salon_id=sid, razorpay_order_id=order_id).first()
        order_status = pay.status if pay else None
    return jsonify(
        {
            "subscription": serialize_subscription(sub),
            "order_status": order_status,
        }
    )


@subscriptions.post("/api/salons/<salon_id>/billing/create-order")
@rate_limit(10, 300, prefix="owner_billing_order")
def owner_billing_create_order(salon_id):
    """Create a server-priced Razorpay Order strictly for the logged-in salon owner."""
    owner = require_staff(salon_id, "owner")
    if not owner:
        return jsonify({"error": "Only the salon owner can purchase a subscription."}), 403
    sid = uuid.UUID(str(salon_id))
    salon = db.session.get(Salon, sid)
    if not salon or not salon.is_active:
        return jsonify({"error": "Salon not found"}), 404

    sub = get_or_init_subscription(sid, create_if_missing=True)
    if sub.status == "revoked":
        return jsonify(
            {
                "error": "This salon's subscription is revoked by the host. Contact support before paying.",
                "code": "subscription_revoked",
            }
        ), 403

    p = pricing_config()
    if not (p["key_id"] and p["key_secret"]):
        return jsonify(
            {
                "error": "Online payments aren't available yet. Please contact support to renew your plan.",
                "code": "payments_not_configured",
            }
        ), 503

    # Server sets price and period — ignore any amount/period sent by the browser!
    receipt = f"lf_{sid.hex[:10]}_{uuid.uuid4().hex[:8]}"
    try:
        order = _razorpay_request(
            "POST",
            "/v1/orders",
            {
                "amount": p["amount_paise"],
                "currency": p["currency"],
                "receipt": receipt,
                "notes": {
                    "salon_id": str(sid),
                    "plan": "premium",
                    "period_days": str(p["period_days"]),
                    "billed_to": "owner",
                },
            },
        )
    except urllib.error.HTTPError:
        return jsonify({"error": "Could not create Razorpay order right now."}), 502
    except Exception:
        return jsonify({"error": "Payment gateway unavailable right now."}), 502

    order_id = str(order.get("id") or "").strip()
    if not order_id:
        return jsonify({"error": "Invalid order response from payment gateway."}), 502

    pay = SubscriptionPayment(
        id=uuid.uuid4(),
        salon_id=sid,
        razorpay_order_id=order_id,
        amount_paise=p["amount_paise"],
        currency=p["currency"],
        period_days=p["period_days"],
        status="created",
        needs_review=False,
        created_at=utcnow(),
    )
    db.session.add(pay)
    db.session.commit()
    return jsonify(
        {
            "key_id": p["key_id"],
            "order_id": order_id,
            "amount_paise": p["amount_paise"],
            "currency": p["currency"],
            "period_days": p["period_days"],
            "salon_name": salon.name,
            "owner_email": owner.email,
        }
    ), 201


# ---------- Razorpay Signature-Verified Webhook (ONLY activation source) ----------

@subscriptions.post("/api/webhooks/razorpay")
def razorpay_webhook():
    raw_body = request.get_data(cache=True, as_text=False) or b""
    sig = request.headers.get("X-Razorpay-Signature")
    event_id = (request.headers.get("x-razorpay-event-id") or "").strip()[:120]
    secret = pricing_config()["webhook_secret"]

    if not secret:
        return jsonify({"error": "Webhook secret not configured"}), 503
    if not verify_razorpay_signature(raw_body, sig, secret):
        return jsonify({"error": "Invalid webhook signature"}), 400

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return jsonify({"error": "Invalid JSON body"}), 400

    event_type = str(payload.get("event") or "").strip()[:80]
    if not event_id:
        # Derive deterministic fallback ID if missing (defensive; Razorpay sends header in prod)
        event_id = "sha256:" + hashlib.sha256(raw_body).hexdigest()[:48]

    now = utcnow()
    # Record idempotent webhook event atomically (blocks duplicate processing)
    if _is_pg():
        claimed = db.session.execute(
            text("SELECT lf_claim_razorpay_event(:eid, :etype, :sum, :now)"),
            {
                "eid": event_id,
                "etype": event_type,
                "sum": json.dumps({"event": event_type}),
                "now": now,
            },
        ).scalar()
        if not claimed:
            return jsonify({"status": "duplicate"}), 200
    else:
        existing = RazorpayWebhookEvent.query.filter_by(event_id=event_id).first()
        if existing and existing.status in ("processed", "ignored"):
            return jsonify({"status": "duplicate"}), 200
        if not existing:
            db.session.add(
                RazorpayWebhookEvent(
                    id=uuid.uuid4(),
                    event_id=event_id,
                    event_type=event_type,
                    status="processing",
                    payload_summary_json={"event": event_type},
                    received_at=now,
                )
            )
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                return jsonify({"status": "duplicate"}), 200

    outcome = "ignored"
    try:
        data = payload.get("payload") or {}
        if event_type in ("order.paid", "payment.captured"):
            pay_ent = (data.get("payment") or {}).get("entity") or {}
            ord_ent = (data.get("order") or {}).get("entity") or {}
            order_id = str(ord_ent.get("id") or pay_ent.get("order_id") or "").strip()
            payment_id = str(pay_ent.get("id") or "").strip() or None
            amount = pay_ent.get("amount") if pay_ent.get("amount") is not None else ord_ent.get("amount")
            currency = pay_ent.get("currency") or ord_ent.get("currency") or "INR"
            if order_id:
                outcome, _ = apply_verified_payment(
                    order_id=order_id,
                    payment_id=payment_id,
                    amount_paise=int(amount) if amount is not None else None,
                    currency=str(currency),
                    source="webhook",
                    now=now,
                )
        elif event_type == "payment.failed":
            pay_ent = (data.get("payment") or {}).get("entity") or {}
            order_id = str(pay_ent.get("order_id") or "").strip() or None
            payment_id = str(pay_ent.get("id") or "").strip() or None
            err_code = str(pay_ent.get("error_code") or pay_ent.get("error_reason") or "payment_failed")
            outcome = apply_verified_failure(
                order_id=order_id, payment_id=payment_id, error_code=err_code, now=now
            )
        elif event_type == "refund.processed":
            ref_ent = (data.get("refund") or {}).get("entity") or {}
            payment_id = str(ref_ent.get("payment_id") or "").strip()
            refund_id = str(ref_ent.get("id") or "").strip()
            if payment_id and refund_id:
                outcome = apply_verified_refund(payment_id=payment_id, refund_id=refund_id, now=now)

        final_status = "ignored" if outcome == "ignored" else "processed"
        if _is_pg():
            db.session.execute(
                text("SELECT lf_finish_razorpay_event(:eid, :st, :now)"),
                {"eid": event_id, "st": final_status, "now": utcnow()},
            )
        else:
            ev = RazorpayWebhookEvent.query.filter_by(event_id=event_id).first()
            if ev:
                ev.status = final_status
                ev.processed_at = utcnow()
        db.session.commit()
    except Exception:
        db.session.rollback()
        if _is_pg():
            try:
                db.session.execute(
                    text("SELECT lf_finish_razorpay_event(:eid, 'failed', :now)"),
                    {"eid": event_id, "now": utcnow()},
                )
                db.session.commit()
            except Exception:
                db.session.rollback()
        return jsonify({"error": "Webhook processing failed"}), 500

    return jsonify({"status": "ok", "outcome": outcome}), 200
