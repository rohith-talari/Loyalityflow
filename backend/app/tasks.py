"""Celery background tasks: timezone QR rotation, expiry sweeps, campaigns & opt-out suppression."""
import calendar
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from celery import shared_task
from flask import current_app
from sqlalchemy import func
from .audit import record_audit
from .extensions import db
from .models import Customer, CustomerProfile, DailyQr, IdempotencyKey, Message, Reward, Salon, Visit, utcnow
from .qr_service import ensure_daily_qr, salon_today
from .security import generate_unsubscribe_token


def deliver_email(*, to: str, subject: str, text: str, from_name: str | None = None, reply_to: str | None = None, unsubscribe_url: str | None = None) -> bool:
    cfg = current_app.config
    host = cfg.get("SMTP_HOST")
    if not host:
        return False

    mail = EmailMessage()
    sender = cfg.get("SMTP_FROM") or "no-reply@loyaltyflow.local"
    display_from = f"{from_name} <{sender}>" if from_name else sender
    mail["From"] = display_from
    mail["To"] = to
    mail["Subject"] = subject
    if reply_to:
        mail["Reply-To"] = reply_to
    if unsubscribe_url:
        mail["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        mail["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

    footer = "\n\nReply STOP to opt out."
    if unsubscribe_url:
        footer = f"\n\nUnsubscribe anytime: {unsubscribe_url}\nOr reply STOP to opt out."
    mail.set_content(text + footer)

    port = int(cfg.get("SMTP_PORT", 587))
    user = cfg.get("SMTP_USER") or ""
    password = cfg.get("SMTP_PASSWORD") or ""
    if cfg.get("SMTP_USE_SSL"):
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(mail)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            if cfg.get("SMTP_USE_TLS", True):
                smtp.starttls()
            if user:
                smtp.login(user, password)
            smtp.send_message(mail)
    return True


def send_otp_email(*, to: str, code: str, salon_name: str, purpose: str, ttl_minutes: int = 10) -> bool:
    """Send a transactional one-time sign-in code email via SMTP (no marketing unsubscribe footer)."""
    cfg = current_app.config
    host = cfg.get("SMTP_HOST")
    if not host:
        if cfg.get("ENV") == "development" and cfg.get("DEV_LOG_OTP"):
            print(f"[DEV OTP] salon={salon_name} purpose={purpose} email={to} code={code}", flush=True)
            return True
        if cfg.get("TESTING"):
            return True
        return False

    verb = {"signup": "finish creating your account", "claim": "claim your stamp card", "login": "sign in"}.get(
        purpose, "sign in"
    )
    mail = EmailMessage()
    sender = cfg.get("SMTP_FROM") or "no-reply@loyaltyflow.local"
    display_from = f"{salon_name} <{sender}>" if salon_name else sender
    mail["From"] = display_from
    mail["To"] = to
    mail["Subject"] = f"Your {salon_name} verification code: {code}"
    mail.set_content(
        f"Your one-time verification code to {verb} at {salon_name} is:\n\n"
        f"    {code}\n\n"
        f"This code expires in {ttl_minutes} minutes. If you didn't request this email, you can safely ignore it."
    )

    port = int(cfg.get("SMTP_PORT", 587))
    user = cfg.get("SMTP_USER") or ""
    password = cfg.get("SMTP_PASSWORD") or ""
    if cfg.get("SMTP_USE_SSL"):
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(mail)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            if cfg.get("SMTP_USE_TLS", True):
                smtp.starttls()
            if user:
                smtp.login(user, password)
            smtp.send_message(mail)
    return True


@shared_task(name="app.tasks.rotate_daily_qrs")
def rotate_daily_qrs() -> dict:
    """Idempotently rotate 60-minute salon QR windows and expire stale tokens per salon timezone."""
    now = utcnow()
    expired = DailyQr.query.filter(
        DailyQr.status == "active",
        DailyQr.expires_at.isnot(None),
        DailyQr.expires_at <= now,
    ).update({"status": "expired", "rotated_at": now}, synchronize_session=False)
    if expired:
        db.session.commit()

    ensured = 0
    # Materialize salon IDs before iterating because ensure_daily_qr commits per salon
    # (which would close a server-side yield_per cursor on PostgreSQL/Neon).
    salon_ids = [row[0] for row in db.session.query(Salon.id).filter_by(is_active=True).all()]
    for sid in salon_ids:
        try:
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
    stale = Reward.query.filter(Reward.status == "available", Reward.expires_at <= now).all()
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
    return {"expired": len(stale)}


@shared_task(name="app.tasks.cleanup_idempotency_keys")
def cleanup_idempotency_keys() -> dict:
    now = utcnow()
    deleted = IdempotencyKey.query.filter(IdempotencyKey.expires_at <= now).delete(synchronize_session=False)
    db.session.commit()
    return {"deleted": deleted}


@shared_task(name="app.growth.send_campaigns")
def send_campaigns(*, now_utc: datetime | None = None, sender=None) -> dict:
    """Queue birthday & win-back emails for opted-in clients; ALWAYS suppress opt-outs before SMTP send."""
    ref_now = now_utc or utcnow()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    mail_fn = sender or deliver_email
    queued_count = 0
    sent_count = 0
    suppressed_count = 0
    failed_count = 0

    for salon in Salon.query.filter_by(is_active=True).all():
        today = salon_today(salon, ref_now)
        winback_days = salon.winback_days or current_app.config["WINBACK_DAYS"]
        rows = (
            db.session.query(CustomerProfile, Customer)
            .join(Customer, Customer.id == CustomerProfile.customer_id)
            .filter(
                CustomerProfile.salon_id == salon.id,
                CustomerProfile.marketing_ok.is_(True),
                CustomerProfile.opted_out_at.is_(None),
                Customer.is_active.is_(True),
            )
            .all()
        )
        for profile, customer in rows:
            due = []
            if salon.birthday_emails_enabled and profile.birthday:
                born = profile.birthday
                bday_day = 28 if (born.month, born.day) == (2, 29) and not calendar.isleap(today.year) else born.day
                if (born.month, bday_day) == (today.month, today.day):
                    due.append(
                        (
                            "birthday",
                            f"birthday-{today.year}",
                            f"Happy birthday from {salon.name}!",
                            f"Happy birthday, {customer.display_name}! Show this email at {salon.name} this week for a birthday treat.",
                        )
                    )
            if salon.winback_emails_enabled:
                last_stamped = db.session.query(func.max(Visit.stamped_at)).filter(
                    Visit.customer_id == customer.id,
                    Visit.salon_id == salon.id,
                    Visit.status == "stamped",
                ).scalar()
                if last_stamped and (ref_now - last_stamped) >= timedelta(days=winback_days):
                    due.append(
                        (
                            "winback",
                            f"winback-{last_stamped.date().isoformat()}",
                            f"We miss you at {salon.name}",
                            f"We miss you, {customer.display_name}. Your {customer.stamps_balance} stamp(s) are waiting at {salon.name}.",
                        )
                    )
            for kind, key, subject, text in due:
                exists = Message.query.filter_by(customer_id=customer.id, key=key).first()
                if not exists:
                    db.session.add(
                        Message(
                            salon_id=salon.id,
                            customer_id=customer.id,
                            kind=kind,
                            key=key,
                            subject=subject,
                            text=text,
                            status="queued",
                            created_at=ref_now,
                        )
                    )
                    queued_count += 1
        db.session.commit()

    # Re-fetch profile consent right before sending every queued message (final STOP suppression gate!).
    pending = (
        db.session.query(Message, CustomerProfile, Salon)
        .join(CustomerProfile, CustomerProfile.customer_id == Message.customer_id)
        .join(Salon, Salon.id == Message.salon_id)
        .filter(Message.status == "queued", Message.sent_at.is_(None))
        .all()
    )
    api_base = current_app.config.get("PUBLIC_API_BASE_URL") or current_app.config["PUBLIC_FRONTEND_BASE_URL"]
    for message, profile, salon in pending:
        if not profile.marketing_ok or profile.opted_out_at is not None:
            message.status = "suppressed"
            message.suppressed_at = ref_now
            message.suppression_reason = profile.opt_out_reason or "opted_out"
            record_audit(
                "campaign.suppressed",
                salon_id=salon.id,
                actor_type="system",
                entity_type="message",
                entity_id=message.id,
                metadata={"customer_id": str(profile.customer_id), "reason": message.suppression_reason},
            )
            suppressed_count += 1
            db.session.commit()
            continue

        unsub_token = generate_unsubscribe_token(
            current_app.config["SECRET_KEY"], str(profile.customer_id), str(salon.id)
        )
        unsub_url = f"{api_base}/api/unsubscribe?token={unsub_token}"
        message.attempts += 1
        try:
            delivered = mail_fn(
                to=profile.email,
                subject=message.subject,
                text=message.text,
                from_name=salon.email_from_name or salon.name,
                reply_to=salon.reply_to_email,
                unsubscribe_url=unsub_url,
            )
            if delivered:
                message.status = "sent"
                message.sent_at = ref_now
                sent_count += 1
            db.session.commit()
        except (OSError, smtplib.SMTPException) as exc:
            message.last_error = str(exc)[:255]
            if message.attempts >= 5:
                message.status = "failed"
            failed_count += 1
            db.session.commit()
            current_app.logger.exception("campaign_email_failed", extra={"fields": {"message_id": str(message.id)}})

    return {
        "queued": queued_count,
        "sent": sent_count,
        "suppressed": suppressed_count,
        "failed": failed_count,
    }
