"""Celery background tasks: timezone QR rotation, expiry sweeps, campaigns, service reminders & SMS/email updates."""
import calendar
import re
import smtplib
import threading
import urllib.error
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from celery import shared_task
from flask import current_app
from sqlalchemy import func
from .audit import record_audit
from .db_rls import cleanup_null_idempotency_keys, list_active_salon_ids, tenant_context
from .email_provider import (
    EmailPayload,
    EmailSendResult,
    email_sender_address,
    get_email_provider,
    release_email_quota,
    reserve_email_quota,
    salon_marketing_emails_sent_today,
)
from .extensions import db
from .models import (
    Customer,
    CustomerProfile,
    DailyQr,
    IdempotencyKey,
    Message,
    Reward,
    Salon,
    SalonService,
    SalonUpdate,
    Staff,
    Visit,
    utcnow,
)
from .qr_service import ensure_daily_qr, salon_today
from .security import format_salon_code, generate_unsubscribe_token
from .sms import (
    deliver_sms,
    get_last_sms_error,
    release_sms_quota,
    reserve_sms_quota,
    salon_marketing_sms_sent_today,
)


def _salon_contact_email(salon: Salon, update: SalonUpdate | None = None) -> str | None:
    if salon.reply_to_email:
        return salon.reply_to_email
    if salon.email:
        return salon.email
    if update and update.created_by_staff_id:
        creator = db.session.get(Staff, update.created_by_staff_id)
        if creator and creator.email:
            return creator.email
    return None


def deliver_email(
    *,
    to: str,
    subject: str,
    text: str,
    from_name: str | None = None,
    reply_to: str | None = None,
    unsubscribe_url: str | None = None,
) -> EmailSendResult:
    """Send a single marketing/reminder email via the configured provider (verified app EMAIL_FROM + salon Reply-To)."""
    cfg = current_app.config
    provider = get_email_provider(cfg)
    sender = email_sender_address(cfg) or "no-reply@loyaltyflow.local"
    return provider.send(
        EmailPayload(
            to=to,
            subject=subject,
            text=text,
            from_email=sender,
            from_name=from_name or str(cfg.get("EMAIL_FROM_NAME") or "LoyaltyFlow"),
            reply_to=reply_to,
            unsubscribe_url=unsubscribe_url,
        )
    )


_otp_error_local = threading.local()


def _redact_secret(text: str | None) -> str:
    if not text:
        return "provider rejected the request"
    cleaned = re.sub(r"xkeysib-[A-Za-z0-9\-_]+", "[REDACTED]", str(text))
    cleaned = re.sub(r"(?i)(bearer|api[-_ ]?key)\s+[A-Za-z0-9\-_\.]+", r"\1 [REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:180]


def get_last_otp_error() -> tuple[str | None, str | None]:
    """Return (code, redacted_message) for the most recent send_otp_email failure on this thread."""
    return getattr(_otp_error_local, "last", (None, None))


def send_otp_email(
    *,
    to: str,
    code: str,
    salon_name: str,
    purpose: str,
    ttl_minutes: int = 10,
    reply_to: str | None = None,
    salon_code: str | None = None,
) -> bool:
    """Send a transactional one-time code email (uses reserved OTP headroom in the shared provider quota)."""
    _otp_error_local.last = (None, None)
    cfg = current_app.config
    provider = get_email_provider(cfg)
    if provider.name == "none":
        _otp_error_local.last = ("email_unconfigured", "Email delivery is not configured on this server yet.")
        return False

    allowed, reason = reserve_email_quota("transactional", cfg)
    if not allowed:
        _otp_error_local.last = ("quota_exhausted", "Daily email limit reached. Please try again later.")
        current_app.logger.error(
            "otp_email_quota_exhausted",
            extra={"fields": {"purpose": purpose, "reason": reason}},
        )
        return False

    verb = {
        "signup": "finish creating your account",
        "claim": "claim your stamp card",
        "verify_salon": "verify your salon email address",
        "reset_password": "reset your password",
        "login": "sign in",
    }.get(purpose, "sign in")
    sender = email_sender_address(cfg) or "no-reply@loyaltyflow.local"
    salon_line = f"{salon_name} (Salon Code: {salon_code})" if salon_code else salon_name
    contact_line = f"\nSalon contact: {reply_to}" if reply_to else ""
    if provider.name == "dev" and cfg.get("ENV") == "development" and cfg.get("DEV_LOG_OTP"):
        print(
            f"[DEV OTP] salon={salon_line} reply_to={reply_to or '-'} purpose={purpose} email={to} code={code}",
            flush=True,
        )
        return True

    res = provider.send(
        EmailPayload(
            to=to,
            subject=f"Your {salon_name} verification code: {code}" + (f" [{salon_code}]" if salon_code else ""),
            text=(
                f"Your one-time verification code to {verb} at {salon_line} is:\n\n"
                f"    {code}\n\n"
                f"This code expires in {ttl_minutes} minutes. If you didn't request this email, you can safely ignore it."
                f"{contact_line}"
            ),
            from_email=sender,
            from_name=salon_name or str(cfg.get("EMAIL_FROM_NAME") or "LoyaltyFlow"),
            reply_to=reply_to,
        )
    )
    if not res.ok:
        release_email_quota("transactional")
        redacted = _redact_secret(res.error or f"{res.provider} rejected the email")
        _otp_error_local.last = ("email_send_failed", redacted)
        current_app.logger.warning(
            "otp_email_send_failed",
            extra={"fields": {"provider": res.provider, "error": redacted}},
        )
        return False
    return True


@shared_task(name="app.tasks.rotate_daily_qrs")
def rotate_daily_qrs() -> dict:
    """Idempotently rotate 60-minute salon QR windows and expire stale tokens per salon timezone."""
    now = utcnow()
    expired = 0
    ensured = 0
    for sid in list_active_salon_ids():
        try:
            with tenant_context(sid):
                expired += DailyQr.query.filter(
                    DailyQr.salon_id == sid,
                    DailyQr.status == "active",
                    DailyQr.expires_at.isnot(None),
                    DailyQr.expires_at <= now,
                ).update({"status": "expired", "rotated_at": now}, synchronize_session=False)
                db.session.commit()
                salon = db.session.get(Salon, sid)
                if not salon or not salon.is_active:
                    continue
                _, raw = ensure_daily_qr(salon, now_utc=now)
                ensured += int(bool(raw))
        except Exception:
            db.session.rollback()
            current_app.logger.exception("rotate_salon_qr_failed", extra={"fields": {"salon_id": str(sid)}})
    return {"ensured": ensured, "expired": expired}


rotate_salon_qrs = rotate_daily_qrs


@shared_task(name="app.tasks.expire_rewards")
def expire_rewards() -> dict:
    now = utcnow()
    expired_total = 0
    for sid in list_active_salon_ids():
        with tenant_context(sid):
            stale = Reward.query.filter(
                Reward.salon_id == sid, Reward.status == "available", Reward.expires_at <= now
            ).all()
            for reward in stale:
                reward.status = "expired"
                record_audit(
                    "reward.expired",
                    salon_id=reward.salon_id,
                    actor_type="system",
                    entity_type="reward",
                    entity_id=reward.id,
                    metadata={"customer_id": str(reward.customer_id), "redemption_code": reward.redemption_code},
                )
            if stale:
                db.session.commit()
                expired_total += len(stale)
    return {"expired": expired_total}


@shared_task(name="app.tasks.cleanup_idempotency_keys")
def cleanup_idempotency_keys() -> dict:
    now = utcnow()
    deleted = 0
    for sid in list_active_salon_ids():
        with tenant_context(sid):
            deleted += IdempotencyKey.query.filter(
                IdempotencyKey.salon_id == sid, IdempotencyKey.expires_at <= now
            ).delete(synchronize_session=False)
            db.session.commit()
    deleted += cleanup_null_idempotency_keys(now)
    db.session.commit()
    return {"deleted": deleted}


def _queue_message_if_new(
    *,
    salon_id,
    customer_id,
    kind: str,
    channel: str,
    key: str,
    subject: str,
    text: str,
    now: datetime,
    priority: str = "marketing",
    update_id=None,
) -> bool:
    if Message.query.filter_by(customer_id=customer_id, key=key).first():
        return False
    db.session.add(
        Message(
            salon_id=salon_id,
            customer_id=customer_id,
            kind=kind,
            channel=channel,
            priority=priority,
            update_id=update_id,
            key=key,
            subject=subject,
            text=text,
            status="queued",
            created_at=now,
        )
    )
    return True


def _recalc_update_counts(update_ids: set) -> None:
    for uid in update_ids:
        if not uid:
            continue
        upd = db.session.get(SalonUpdate, uid)
        if not upd:
            continue
        counts = dict(
            db.session.query(Message.status, func.count(Message.id))
            .filter(Message.update_id == uid)
            .group_by(Message.status)
            .all()
        )
        q_cnt = int(counts.get("queued", 0))
        s_cnt = int(counts.get("sent", 0))
        f_cnt = int(counts.get("failed", 0))
        sup_cnt = int(counts.get("suppressed", 0))
        upd.queued_count = q_cnt
        upd.sent_count = s_cnt
        upd.failed_count = f_cnt
        upd.suppressed_count = sup_cnt
        if not upd.send_email and not upd.send_sms:
            upd.status = "published"
        elif q_cnt > 0 and s_cnt == 0 and f_cnt == 0:
            upd.status = "queued"
        elif q_cnt > 0 or f_cnt > 0:
            upd.status = "partial"
        else:
            upd.status = "sent"
    if update_ids:
        db.session.commit()


def _flush_queued_messages(*, ref_now: datetime, sender=None, sms_sender=None, only_salon_id=None) -> dict:
    """Re-verify consent, per-salon daily cap, and shared OTP-reserving email quota right before sending."""
    mail_fn = sender or deliver_email
    sms_fn = sms_sender or deliver_sms
    sent_count = 0
    sms_sent_count = 0
    suppressed_count = 0
    failed_count = 0
    deferred_count = 0
    touched_updates: set = set()
    salon_sent_cache: dict = {}
    salon_sms_sent_cache: dict = {}

    stale_cutoff = ref_now - timedelta(minutes=15)
    q = (
        db.session.query(Message, CustomerProfile, Salon)
        .join(CustomerProfile, CustomerProfile.customer_id == Message.customer_id)
        .join(Salon, Salon.id == Message.salon_id)
        .filter(
            Message.sent_at.is_(None),
            (Message.status == "queued") | ((Message.status == "sending") & (Message.claimed_at < stale_cutoff)),
        )
        .order_by(Message.created_at.asc())
    )
    if only_salon_id is not None:
        q = q.filter(Message.salon_id == only_salon_id)

    pending = q.all()
    api_base = current_app.config.get("PUBLIC_API_BASE_URL") or current_app.config.get("PUBLIC_CUSTOMER_BASE_URL") or ""
    for message, profile, salon in pending:
        # Atomically claim row before calling provider so concurrent workers or provider switches never double-send.
        claimed = db.session.query(Message).filter(
            Message.id == message.id,
            Message.sent_at.is_(None),
            (Message.status == "queued") | ((Message.status == "sending") & (Message.claimed_at < stale_cutoff)),
        ).update({"status": "sending", "claimed_at": ref_now}, synchronize_session=False)
        db.session.commit()
        if not claimed:
            continue
        db.session.refresh(message)

        if message.update_id:
            touched_updates.add(message.update_id)
        channel = message.channel or "email"
        email_allowed = bool(profile.marketing_ok and profile.opted_out_at is None)
        sms_allowed = bool(profile.sms_ok and profile.opted_out_at is None and profile.phone)

        if (channel == "email" and not email_allowed) or (channel == "sms" and not sms_allowed):
            message.status = "suppressed"
            message.suppressed_at = ref_now
            message.suppression_reason = profile.opt_out_reason or ("missing_phone" if channel == "sms" and not profile.phone else "opted_out")
            record_audit(
                "campaign.suppressed",
                salon_id=salon.id,
                actor_type="system",
                entity_type="message",
                entity_id=message.id,
                metadata={"customer_id": str(profile.customer_id), "channel": channel, "reason": message.suppression_reason},
            )
            suppressed_count += 1
            db.session.commit()
            continue

        if channel == "email":
            # 1. Per-salon daily limit (leaves remaining messages queued for next window)
            if salon.id not in salon_sent_cache:
                salon_sent_cache[salon.id] = salon_marketing_emails_sent_today(salon.id, now_utc=ref_now)
            if salon_sent_cache[salon.id] >= int(salon.daily_email_limit if salon.daily_email_limit is not None else 100):
                message.status = "queued"
                message.claimed_at = None
                db.session.commit()
                deferred_count += 1
                continue

            # 2. Shared provider quota (strictly stops before OTP-reserved headroom)
            quota_ok, quota_reason = reserve_email_quota(message.priority or "marketing", current_app.config, now_utc=ref_now)
            if not quota_ok:
                message.status = "queued"
                message.claimed_at = None
                db.session.commit()
                deferred_count += 1
                current_app.logger.info(
                    "marketing_email_deferred_for_quota",
                    extra={"fields": {"salon_id": str(salon.id), "reason": quota_reason}},
                )
                continue
        elif channel == "sms":
            # 1. Per-salon daily SMS limit (leaves remaining messages queued for next window)
            if salon.id not in salon_sms_sent_cache:
                salon_sms_sent_cache[salon.id] = salon_marketing_sms_sent_today(salon.id, now_utc=ref_now)
            if salon_sms_sent_cache[salon.id] >= int(salon.daily_sms_limit if salon.daily_sms_limit is not None else 50):
                message.status = "queued"
                message.claimed_at = None
                db.session.commit()
                deferred_count += 1
                continue

            # 2. Shared global SMS quota (reserves OTP headroom)
            sms_quota_ok, sms_quota_reason = reserve_sms_quota(
                message.priority or "marketing", current_app.config, now_utc=ref_now
            )
            if not sms_quota_ok:
                message.status = "queued"
                message.claimed_at = None
                db.session.commit()
                deferred_count += 1
                current_app.logger.info(
                    "marketing_sms_deferred_for_quota",
                    extra={"fields": {"salon_id": str(salon.id), "reason": sms_quota_reason}},
                )
                continue

        message.attempts += 1
        try:
            if channel == "sms":
                s_code = format_salon_code(salon.id)
                try:
                    delivered = sms_fn(to=profile.phone, text=message.text, salon_name=salon.name, salon_code=s_code)
                except TypeError:
                    delivered = sms_fn(to=profile.phone, text=message.text, salon_name=salon.name)
                if delivered:
                    message.status = "sent"
                    message.sent_at = ref_now
                    message.claimed_at = None
                    sms_sent_count += 1
                    sent_count += 1
                    salon_sms_sent_cache[salon.id] = salon_sms_sent_cache.get(salon.id, 0) + 1
                else:
                    release_sms_quota(message.priority or "marketing", now_utc=ref_now)
                    sms_code, sms_err = get_last_sms_error()
                    message.last_error = (sms_err or "SMS provider rejected message")[:255]
                    message.claimed_at = None
                    if sms_code == "sms_unconfigured" or message.attempts >= 5:
                        message.status = "failed"
                    else:
                        message.status = "queued"
                    failed_count += 1
            else:
                unsub_token = generate_unsubscribe_token(
                    current_app.config["SECRET_KEY"], str(profile.customer_id), str(salon.id)
                )
                unsub_url = f"{api_base}/api/unsubscribe?token={unsub_token}" if api_base else None
                upd_obj = db.session.get(SalonUpdate, message.update_id) if message.update_id else None
                raw_res = mail_fn(
                    to=profile.email,
                    subject=message.subject,
                    text=message.text,
                    from_name=salon.email_from_name or salon.name,
                    reply_to=_salon_contact_email(salon, upd_obj),
                    unsubscribe_url=unsub_url,
                )
                if isinstance(raw_res, EmailSendResult):
                    delivered = raw_res.ok
                    if raw_res.provider_message_id:
                        message.provider_message_id = raw_res.provider_message_id
                    if not raw_res.ok:
                        message.last_error = (raw_res.error or "Email provider rejected message")[:255]
                else:
                    delivered = bool(raw_res)

                if delivered:
                    message.status = "sent"
                    message.sent_at = ref_now
                    message.claimed_at = None
                    sent_count += 1
                    salon_sent_cache[salon.id] = salon_sent_cache.get(salon.id, 0) + 1
                else:
                    release_email_quota(message.priority or "marketing", now_utc=ref_now)
                    message.claimed_at = None
                    if message.attempts >= 5:
                        message.status = "failed"
                    else:
                        message.status = "queued"
                    failed_count += 1
            db.session.commit()
        except (OSError, smtplib.SMTPException, urllib.error.URLError) as exc:
            if channel == "email":
                release_email_quota(message.priority or "marketing", now_utc=ref_now)
            elif channel == "sms":
                release_sms_quota(message.priority or "marketing", now_utc=ref_now)
            message.last_error = str(exc)[:255]
            message.claimed_at = None
            if message.attempts >= 5:
                message.status = "failed"
            else:
                message.status = "queued"
            failed_count += 1
            db.session.commit()
            current_app.logger.exception(
                "campaign_delivery_failed",
                extra={"fields": {"message_id": str(message.id), "channel": channel}},
            )

    _recalc_update_counts(touched_updates)
    return {
        "sent": sent_count,
        "sms_sent": sms_sent_count,
        "suppressed": suppressed_count,
        "failed": failed_count,
        "deferred": deferred_count,
    }


def dispatch_salon_update(update_id, *, salon_id=None, now_utc: datetime | None = None, sender=None, sms_sender=None) -> dict:
    """Queue and attempt delivery of a SalonUpdate via email and/or SMS to opted-in clients."""
    from contextlib import nullcontext

    ctx = tenant_context(salon_id) if salon_id is not None else nullcontext()
    with ctx:
        return _dispatch_salon_update_scoped(update_id, now_utc=now_utc, sender=sender, sms_sender=sms_sender)


def _dispatch_salon_update_scoped(update_id, *, now_utc: datetime | None = None, sender=None, sms_sender=None) -> dict:
    ref_now = now_utc or utcnow()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    update = db.session.get(SalonUpdate, update_id)
    if not update:
        return {"queued": 0, "sent": 0, "sms_sent": 0, "suppressed": 0, "failed": 0}
    salon = db.session.get(Salon, update.salon_id)
    if not salon or not salon.is_active:
        return {"queued": 0, "sent": 0, "sms_sent": 0, "suppressed": 0, "failed": 0}
    from .subscriptions import is_salon_entitled_for_updates

    if not is_salon_entitled_for_updates(salon.id, now=ref_now)[0]:
        return {"queued": 0, "sent": 0, "sms_sent": 0, "suppressed": 0, "failed": 0, "paused": True}

    queued = 0
    rows = (
        db.session.query(CustomerProfile, Customer)
        .join(Customer, Customer.id == CustomerProfile.customer_id)
        .filter(
            CustomerProfile.salon_id == salon.id,
            CustomerProfile.opted_out_at.is_(None),
            Customer.is_active.is_(True),
        )
        .all()
    )
    cust_base = (current_app.config.get("PUBLIC_CUSTOMER_BASE_URL") or "").rstrip("/")
    menu_hint = f"\n\nView services & prices: {cust_base}/menu?salon={salon.id}" if cust_base else ""
    salon_code = format_salon_code(salon.id)
    contact_email = _salon_contact_email(salon, update)
    salon_footer = f"\n\nSalon: {salon.name} (Code: {salon_code})" + (f" · Contact: {contact_email}" if contact_email else "")

    for profile, customer in rows:
        if update.send_email and profile.marketing_ok:
            if _queue_message_if_new(
                salon_id=salon.id,
                customer_id=customer.id,
                kind="salon_update",
                channel="email",
                priority="marketing",
                update_id=update.id,
                key=f"upd-{update.id}-email",
                subject=f"{salon.name} [{salon_code}]: {update.title}",
                text=f"Hi {customer.display_name},\n\n{update.body}{menu_hint}{salon_footer}",
                now=ref_now,
            ):
                queued += 1
        if update.send_sms and profile.sms_ok and profile.phone:
            if _queue_message_if_new(
                salon_id=salon.id,
                customer_id=customer.id,
                kind="salon_update",
                channel="sms",
                priority="marketing",
                update_id=update.id,
                key=f"upd-{update.id}-sms",
                subject=update.title,
                text=f"{update.title} — {update.body}",
                now=ref_now,
            ):
                queued += 1
    db.session.commit()
    flushed = _flush_queued_messages(ref_now=ref_now, sender=sender, sms_sender=sms_sender, only_salon_id=salon.id)
    _recalc_update_counts({update.id})
    return {"queued": queued, **flushed}


@shared_task(name="app.growth.send_campaigns")
def send_campaigns(*, now_utc: datetime | None = None, sender=None, sms_sender=None, only_salon_id=None) -> dict:
    """Queue birthday, win-back, and haircut/treatment reminders (email + SMS); ALWAYS suppress opt-outs."""
    ref_now = now_utc or utcnow()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    queued_count = 0
    totals = {"sent": 0, "sms_sent": 0, "suppressed": 0, "failed": 0, "deferred": 0}

    salon_ids = [only_salon_id] if only_salon_id is not None else list_active_salon_ids()
    for sid in salon_ids:
        with tenant_context(sid):
            salon = db.session.get(Salon, sid)
            if not salon or not salon.is_active:
                continue
            from .subscriptions import is_salon_entitled_for_updates

            if not is_salon_entitled_for_updates(salon.id, now=ref_now)[0]:
                continue
            today = salon_today(salon, ref_now)
            winback_days = salon.winback_days or current_app.config["WINBACK_DAYS"]
            reminder_services = (
                SalonService.query.filter(
                    SalonService.salon_id == salon.id,
                    SalonService.is_active.is_(True),
                    SalonService.reminder_days.isnot(None),
                ).all()
                if salon.service_reminders_enabled
                else []
            )
            services_by_id = {s.id: s for s in reminder_services}
            default_haircut = next(
                (s for s in sorted(reminder_services, key=lambda x: x.reminder_days) if "haircut" in s.name.lower() or "hair cut" in s.name.lower()),
                None,
            )

            rows = (
                db.session.query(CustomerProfile, Customer)
                .join(Customer, Customer.id == CustomerProfile.customer_id)
                .filter(
                    CustomerProfile.salon_id == salon.id,
                    CustomerProfile.opted_out_at.is_(None),
                    Customer.is_active.is_(True),
                    (CustomerProfile.marketing_ok.is_(True)) | (CustomerProfile.sms_ok.is_(True)),
                )
                .all()
            )
            cust_base = (current_app.config.get("PUBLIC_CUSTOMER_BASE_URL") or "").rstrip("/")
            menu_link = f"\n\nSee our latest menu: {cust_base}/menu?salon={salon.id}" if cust_base else ""

            for profile, customer in rows:
                email_ok = bool(profile.marketing_ok)
                sms_ok = bool(profile.sms_ok and profile.phone and salon.sms_reminders_enabled)

                if email_ok and salon.birthday_emails_enabled and profile.birthday:
                    born = profile.birthday
                    bday_day = 28 if (born.month, born.day) == (2, 29) and not calendar.isleap(today.year) else born.day
                    if (born.month, bday_day) == (today.month, today.day):
                        if _queue_message_if_new(
                            salon_id=salon.id,
                            customer_id=customer.id,
                            kind="birthday",
                            channel="email",
                            key=f"birthday-{today.year}",
                            subject=f"Happy birthday from {salon.name}!",
                            text=f"Happy birthday, {customer.display_name}! Show this email at {salon.name} this week for a birthday treat.",
                            now=ref_now,
                        ):
                            queued_count += 1

                last_stamped = db.session.query(func.max(Visit.stamped_at)).filter(
                    Visit.customer_id == customer.id,
                    Visit.salon_id == salon.id,
                    Visit.status == "stamped",
                ).scalar()

                if email_ok and salon.winback_emails_enabled and last_stamped and (ref_now - last_stamped) >= timedelta(days=winback_days):
                    if _queue_message_if_new(
                        salon_id=salon.id,
                        customer_id=customer.id,
                        kind="winback",
                        channel="email",
                        key=f"winback-{last_stamped.date().isoformat()}",
                        subject=f"We miss you at {salon.name}",
                        text=f"We miss you, {customer.display_name}. Your {customer.stamps_balance} stamp(s) are waiting at {salon.name}.",
                        now=ref_now,
                    ):
                        queued_count += 1

                if salon.service_reminders_enabled and services_by_id:
                    from .models import VisitService

                    tagged_map: dict = {}
                    for svc_id, svc_last in (
                        db.session.query(Visit.service_id, func.max(Visit.stamped_at))
                        .filter(
                            Visit.customer_id == customer.id,
                            Visit.salon_id == salon.id,
                            Visit.status == "stamped",
                            Visit.service_id.isnot(None),
                        )
                        .group_by(Visit.service_id)
                        .all()
                    ):
                        if svc_id and svc_last:
                            tagged_map[svc_id] = svc_last
                    for svc_id, svc_last in (
                        db.session.query(VisitService.service_id, func.max(Visit.stamped_at))
                        .join(Visit, Visit.id == VisitService.visit_id)
                        .filter(
                            Visit.customer_id == customer.id,
                            Visit.salon_id == salon.id,
                            VisitService.salon_id == salon.id,
                            Visit.status == "stamped",
                            VisitService.service_id.isnot(None),
                        )
                        .group_by(VisitService.service_id)
                        .all()
                    ):
                        if svc_id and svc_last and (svc_id not in tagged_map or svc_last > tagged_map[svc_id]):
                            tagged_map[svc_id] = svc_last
                    tagged = list(tagged_map.items())
                    candidates: list[tuple[SalonService, datetime]] = []
                    for svc_id, svc_last in tagged:
                        svc = services_by_id.get(svc_id)
                        if svc and svc_last and (ref_now - svc_last) >= timedelta(days=svc.reminder_days):
                            candidates.append((svc, svc_last))

                    if not tagged and last_stamped:
                        fallback_svc = services_by_id.get(profile.preferred_service_id) or default_haircut
                        if fallback_svc and (ref_now - last_stamped) >= timedelta(days=fallback_svc.reminder_days):
                            candidates.append((fallback_svc, last_stamped))

                    for svc, svc_last in candidates:
                        days_ago = max(1, (ref_now - svc_last).days)
                        s_code = format_salon_code(salon.id)
                        contact_email = salon.reply_to_email or salon.email
                        subj = f"Time for your next {svc.name} at {salon.name} [{s_code}]"
                        email_text = (
                            f"Hi {customer.display_name},\n\n"
                            f"It's been {days_ago} days since your last {svc.name} at {salon.name}. "
                            f"Drop in soon to keep your look fresh and collect another stamp!"
                            f"{menu_link}"
                            f"\n\nSalon: {salon.name} (Code: {s_code})"
                            + (f" · Contact: {contact_email}" if contact_email else "")
                        )
                        sms_text = (
                            f"Hi {customer.display_name}, time for your next {svc.name}? "
                            f"It's been {days_ago} days since your last visit. Visit us soon & collect a stamp!"
                        )
                        if email_ok:
                            if _queue_message_if_new(
                                salon_id=salon.id,
                                customer_id=customer.id,
                                kind="service_reminder",
                                channel="email",
                                key=f"svc-{svc.id}-{svc_last.date().isoformat()}-email",
                                subject=subj,
                                text=email_text,
                                now=ref_now,
                            ):
                                queued_count += 1
                        if sms_ok:
                            if _queue_message_if_new(
                                salon_id=salon.id,
                                customer_id=customer.id,
                                kind="service_reminder",
                                channel="sms",
                                key=f"svc-{svc.id}-{svc_last.date().isoformat()}-sms",
                                subject=subj,
                                text=sms_text,
                                now=ref_now,
                            ):
                                queued_count += 1
            db.session.commit()

            flushed = _flush_queued_messages(ref_now=ref_now, sender=sender, sms_sender=sms_sender, only_salon_id=sid)
            for k in totals:
                totals[k] += flushed.get(k, 0)

    return {"queued": queued_count, **totals}
