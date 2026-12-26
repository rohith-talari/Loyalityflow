"""Transactional loyalty engine: geofenced scan-to-stamp, void/reversal, badges, referrals, rewards & card reissue."""
import uuid
from datetime import datetime, timedelta
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .extensions import db
from .geo import haversine_meters, parse_accuracy, parse_coordinates
from .idempotency import (
    IdempotencyConflictError,
    canonical_request_hash,
    lookup_idempotent_response,
    save_idempotent_response,
)
from .member_qr import BADGE_THRESHOLDS, BADGE_TIERS, compute_loyalty_badge, serialize_badge_shelf
from .models import (
    Customer,
    CustomerBadge,
    CustomerProfile,
    LoyaltyProgram,
    MemberTokenHistory,
    ReferralAward,
    Reward,
    Salon,
    StampLedger,
    Visit,
    utcnow,
)
from .qr_service import validate_daily_token
from .security import new_redemption_code, new_token, token_hash


class LoyaltyError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "loyalty_error", extra: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra or {}


def sync_customer_badges(
    *,
    customer: Customer,
    salon_id,
    source_visit_id=None,
    now: datetime | None = None,
) -> list[str]:
    """Ensure every earned badge (Bronze at signup, Silver 4, Gold 8, VIP 16) is saved permanently in customer_badges."""
    ts = now or utcnow()
    lifetime = max(0, int(customer.lifetime_stamps or 0))
    existing = {
        row[0]
        for row in db.session.execute(
            select(CustomerBadge.badge).where(CustomerBadge.customer_id == customer.id)
        ).all()
    }
    newly_unlocked: list[str] = []
    highest = "Bronze"
    for threshold, name in BADGE_TIERS:
        if lifetime >= threshold:
            highest = name
            if name not in existing:
                db.session.add(
                    CustomerBadge(
                        customer_id=customer.id,
                        salon_id=salon_id,
                        badge=name,
                        source_visit_id=source_visit_id if threshold > 0 else None,
                        unlocked_at=ts,
                    )
                )
                newly_unlocked.append(name)
    customer.loyalty_badge = highest
    return newly_unlocked


def _revoke_unearned_badges(
    *,
    customer: Customer,
    salon_id,
    actor_staff_id,
    visit_id,
) -> list[str]:
    """On stamp void, remove badges whose threshold exceeds updated lifetime_stamps (always keep Bronze)."""
    lifetime = max(0, int(customer.lifetime_stamps or 0))
    rows = CustomerBadge.query.filter_by(customer_id=customer.id).all()
    revoked: list[str] = []
    remaining_highest = "Bronze"
    highest_threshold = 0
    for row in rows:
        threshold = BADGE_THRESHOLDS.get(row.badge, 0)
        if threshold > 0 and lifetime < threshold:
            revoked.append(row.badge)
            db.session.delete(row)
            record_audit(
                "badge.revoked",
                salon_id=salon_id,
                actor_staff_id=actor_staff_id,
                actor_type="staff",
                entity_type="customer",
                entity_id=customer.id,
                metadata={
                    "member_code": customer.member_code,
                    "badge": row.badge,
                    "lifetime_stamps_after": lifetime,
                    "voided_visit_id": str(visit_id),
                },
            )
        elif threshold >= highest_threshold:
            highest_threshold = threshold
            remaining_highest = row.badge
    customer.loyalty_badge = remaining_highest
    return revoked


def _available_rewards_count(customer_id, now: datetime) -> int:
    return int(
        db.session.execute(
            select(func.count(Reward.id)).where(
                Reward.customer_id == customer_id,
                Reward.status == "available",
                Reward.expires_at > now,
            )
        ).scalar_one()
        or 0
    )


def _apply_stamps(
    *,
    salon: Salon,
    customer: Customer,
    program: LoyaltyProgram,
    visit_id,
    delta: int,
    entry_type: str,
    source_type: str,
    now: datetime,
    metadata: dict | None = None,
) -> tuple[list[Reward], str, bool, dict, list[str]]:
    """Credit delta stamps, update lifetime_stamps & permanent customer_badges, append ledger, unlock rewards."""
    previous_badge = customer.loyalty_badge or "Bronze"
    customer.stamps_balance += delta
    if delta > 0:
        customer.lifetime_stamps = (customer.lifetime_stamps or 0) + delta
    unlocked: list[Reward] = []
    db.session.add(
        StampLedger(
            salon_id=salon.id,
            customer_id=customer.id,
            visit_id=visit_id,
            entry_type=entry_type,
            delta=delta,
            balance_after=customer.stamps_balance,
            metadata_json=metadata or {},
            created_at=now,
        )
    )
    while customer.stamps_balance >= program.stamps_required:
        customer.stamps_balance -= program.stamps_required
        redemption_code = new_redemption_code()
        reward = Reward(
            salon_id=salon.id,
            customer_id=customer.id,
            source_visit_id=visit_id,
            source_type=source_type,
            reward_name=program.reward_name,
            redemption_code=redemption_code,
            redemption_token_hash=token_hash(redemption_code),
            status="available",
            expires_at=now + timedelta(days=program.reward_validity_days),
            created_at=now,
        )
        db.session.add(reward)
        db.session.flush()
        unlocked.append(reward)
        db.session.add(
            StampLedger(
                salon_id=salon.id,
                customer_id=customer.id,
                visit_id=visit_id if len(unlocked) == 1 else None,
                entry_type="reward_unlock",
                delta=-program.stamps_required,
                balance_after=customer.stamps_balance,
                metadata_json={"reward_id": str(reward.id), "trigger": entry_type, "source_visit_id": str(visit_id)},
                created_at=now,
            )
        )

    newly_unlocked = sync_customer_badges(
        customer=customer,
        salon_id=salon.id,
        source_visit_id=visit_id,
        now=now,
    )
    for badge_name in newly_unlocked:
        record_audit(
            "badge.unlocked",
            salon_id=salon.id,
            actor_type="system",
            entity_type="customer",
            entity_id=customer.id,
            metadata={
                "member_code": customer.member_code,
                "badge": badge_name,
                "lifetime_stamps": customer.lifetime_stamps,
                "source_visit_id": str(visit_id) if visit_id else None,
            },
        )
    avail_count = _available_rewards_count(customer.id, now)
    badge_info = compute_loyalty_badge(
        lifetime_stamps=customer.lifetime_stamps,
        stamps_balance=customer.stamps_balance,
        stamps_required=program.stamps_required,
        available_rewards_count=avail_count,
    )
    customer.loyalty_badge = badge_info["tier"]
    badge_upgraded = badge_info["tier"] != previous_badge
    return unlocked, previous_badge, badge_upgraded, badge_info, newly_unlocked


def _reverse_stamps(
    *,
    salon: Salon,
    customer: Customer,
    program: LoyaltyProgram,
    staff,
    visit_id,
    delta: int,
    reason: str,
    now: datetime,
    prefer_source_type: str | None = None,
) -> dict:
    """Reverse `delta` stamps atomically, voiding dependent rewards if balance would drop below 0."""
    stamps_req = program.stamps_required
    balance_before = customer.stamps_balance
    voided_rewards: list[dict] = []
    remaining_to_remove = max(0, int(delta))

    while remaining_to_remove > 0:
        if customer.stamps_balance >= 1:
            customer.stamps_balance -= 1
            remaining_to_remove -= 1
            continue

        # Balance is 0: void the reward unlocked by this visit first, otherwise the newest non-voided reward.
        reward_q = (
            select(Reward)
            .where(
                Reward.customer_id == customer.id,
                Reward.salon_id == salon.id,
                Reward.source_visit_id == visit_id,
                Reward.status != "voided",
            )
            .order_by(Reward.created_at.desc())
            .with_for_update()
        )
        if prefer_source_type:
            reward = db.session.execute(
                reward_q.where(Reward.source_type == prefer_source_type)
            ).scalars().first() or db.session.execute(reward_q).scalars().first()
        else:
            reward = db.session.execute(reward_q).scalars().first()

        if not reward:
            reward = db.session.execute(
                select(Reward)
                .where(
                    Reward.customer_id == customer.id,
                    Reward.salon_id == salon.id,
                    Reward.status != "voided",
                )
                .order_by(Reward.created_at.desc())
                .with_for_update()
            ).scalars().first()

        if reward:
            prev_status = reward.status
            reward.status = "voided"
            reward.voided_at = now
            reward.voided_by_staff_id = staff.id
            reward.void_reason = f"Stamp voided: {reason}"[:255]
            customer.stamps_balance += stamps_req - 1
            remaining_to_remove -= 1
            voided_rewards.append(
                {
                    "reward_id": str(reward.id),
                    "redemption_code": reward.redemption_code,
                    "previous_status": prev_status,
                    "was_already_redeemed": prev_status == "redeemed",
                }
            )
            record_audit(
                "reward.voided",
                salon_id=salon.id,
                actor_staff_id=staff.id,
                actor_type="staff",
                entity_type="reward",
                entity_id=reward.id,
                metadata={
                    "customer_id": str(customer.id),
                    "redemption_code": reward.redemption_code,
                    "previous_status": prev_status,
                    "was_already_redeemed": prev_status == "redeemed",
                    "reason": f"Stamp voided: {reason}"[:255],
                    "voided_visit_id": str(visit_id),
                },
            )
        else:
            # No reward exists to reclaim; stop without going negative.
            break

    customer.lifetime_stamps = max(0, (customer.lifetime_stamps or 0) - max(0, int(delta)))
    net_delta = customer.stamps_balance - balance_before
    db.session.add(
        StampLedger(
            salon_id=salon.id,
            customer_id=customer.id,
            visit_id=visit_id,
            entry_type="adjustment",
            delta=net_delta,
            balance_after=customer.stamps_balance,
            metadata_json={
                "action": "stamp_voided",
                "reason": reason[:200],
                "stamps_reversed": delta,
                "voided_rewards": [r["reward_id"] for r in voided_rewards],
            },
            created_at=now,
        )
    )
    revoked_badges = _revoke_unearned_badges(
        customer=customer,
        salon_id=salon.id,
        actor_staff_id=staff.id,
        visit_id=visit_id,
    )
    return {
        "stamps_balance": customer.stamps_balance,
        "lifetime_stamps": customer.lifetime_stamps,
        "loyalty_badge": customer.loyalty_badge,
        "voided_rewards": voided_rewards,
        "revoked_badges": revoked_badges,
    }


def _build_stamp_response(
    *,
    visit: Visit,
    customer: Customer,
    program: LoyaltyProgram,
    badge_info: dict,
    previous_badge: str,
    badge_upgraded: bool,
    newly_unlocked_badges: list[str],
    first_reward: Reward | None,
    referral_bonus_awarded: bool,
    already_stamped: bool,
    cooldown_hours: int,
    ref_time: datetime,
    salon: Salon | None = None,
) -> dict:
    earned_rows = CustomerBadge.query.filter_by(customer_id=customer.id).order_by(CustomerBadge.unlocked_at.asc()).all()
    shelf = serialize_badge_shelf(earned_rows=earned_rows, lifetime_stamps=customer.lifetime_stamps)
    return {
        "status": "stamped",
        "already_stamped": already_stamped,
        "visit_id": str(visit.id),
        "customer_id": str(customer.id),
        "member_code": customer.member_code,
        "salon_id": str(salon.id) if salon else str(customer.salon_id),
        "salon_name": salon.name if salon else None,
        "timezone": salon.timezone if salon else None,
        "name": customer.display_name,
        "stamps": customer.stamps_balance,
        "stamps_balance": customer.stamps_balance,
        "lifetime_stamps": customer.lifetime_stamps,
        "required": program.stamps_required,
        "program_reward_name": program.reward_name,
        "reward_validity_days": program.reward_validity_days,
        "loyalty_badge": badge_info["tier"],
        "badge_display": badge_info["display"],
        "reward_ready": badge_info["reward_ready"],
        "previous_badge": prev_badge_safe(previous_badge),
        "badge_upgraded": badge_upgraded,
        "newly_unlocked_badges": newly_unlocked_badges,
        "badges": shelf["badges"],
        "next_badge": shelf["next_badge"],
        "stamps_to_next_badge": shelf["stamps_to_next_badge"],
        "badge_progress_pct": shelf["progress_pct"],
        "reward_unlocked": bool(first_reward),
        "reward_id": str(first_reward.id) if first_reward else None,
        "reward_name": first_reward.reward_name if first_reward else None,
        "reward_code": first_reward.redemption_code if first_reward else None,
        "referral_bonus_awarded": referral_bonus_awarded,
        "distance_meters": round(visit.distance_meters, 1) if visit.distance_meters is not None else None,
        "stamped_at": visit.stamped_at.isoformat() if visit.stamped_at else ref_time.isoformat(),
        "next_eligible_at": (ref_time + timedelta(hours=cooldown_hours)).isoformat()
        if cooldown_hours > 0
        else ref_time.isoformat(),
    }


def prev_badge_safe(val: str | None) -> str:
    return val or "Bronze"


def scan_to_stamp_atomic(
    *,
    salon: Salon,
    customer: Customer,
    qr_token: str,
    latitude,
    longitude,
    accuracy_meters=None,
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict, int]:
    """Direct customer scan-to-stamp: validates QR, geolocation, cooldown, and credits atomically & idempotently."""
    now = now_utc or utcnow()
    if customer.salon_id != salon.id or not customer.is_active:
        raise LoyaltyError("Your account belongs to a different salon", 403, "salon_mismatch")

    daily = validate_daily_token(salon, qr_token, now_utc=now)
    if not daily:
        raise LoyaltyError(
            "This salon QR has expired or rotated. Scan the latest QR on the reception screen.",
            410,
            "qr_expired",
        )

    scope = f"visit.scan:{daily.id}"
    req_hash = canonical_request_hash(
        scope,
        {"customer_id": str(customer.id), "daily_qr_id": str(daily.id)},
    )
    try:
        cached = lookup_idempotent_response(salon.id, scope, idempotency_key, req_hash)
        if cached is not None:
            return cached[0], cached[1]
    except IdempotencyConflictError as exc:
        raise LoyaltyError(str(exc), 409, "idempotency_conflict") from exc

    coords = parse_coordinates(latitude, longitude)
    if not coords:
        raise LoyaltyError(
            "Location permission is required to verify you are at the salon.",
            400,
            "invalid_location",
        )
    if salon.latitude is None or salon.longitude is None:
        raise LoyaltyError(
            "Salon location has not been configured yet. Ask the salon owner to set it in Settings.",
            409,
            "salon_location_not_set",
        )

    distance = haversine_meters(coords[0], coords[1], float(salon.latitude), float(salon.longitude))
    radius = int(salon.geofence_radius_meters or 100)
    accuracy = parse_accuracy(accuracy_meters)

    try:
        profile = db.session.get(CustomerProfile, customer.id)
        lock_ids = [customer.id]
        potential_referrer_id = None
        if profile and profile.referred_by and profile.referred_by != customer.id:
            potential_referrer_id = profile.referred_by
            lock_ids.append(potential_referrer_id)
        lock_ids.sort(key=lambda x: str(x))

        locked_customers = {
            c.id: c
            for c in db.session.execute(
                select(Customer)
                .where(Customer.id.in_(lock_ids), Customer.salon_id == salon.id)
                .order_by(Customer.id.asc())
                .with_for_update()
            ).scalars().all()
        }
        locked_cust = locked_customers.get(customer.id)
        if not locked_cust or not locked_cust.is_active:
            db.session.rollback()
            raise LoyaltyError("Customer account is inactive", 403, "customer_inactive")

        program = db.session.execute(
            select(LoyaltyProgram)
            .where(LoyaltyProgram.salon_id == salon.id, LoyaltyProgram.is_active.is_(True))
            .with_for_update()
        ).scalar_one_or_none()
        if not program:
            db.session.rollback()
            raise LoyaltyError("No active loyalty program configured", 409, "program_missing")

        # Double-scan protection: if already stamped for this active 60-minute QR window, return idempotently (1 stamp).
        existing_visit = db.session.execute(
            select(Visit).where(
                Visit.customer_id == locked_cust.id,
                Visit.daily_qr_id == daily.id,
                Visit.status == "stamped",
            )
        ).scalar_one_or_none()
        if existing_visit:
            avail_count = _available_rewards_count(locked_cust.id, now)
            badge_info = compute_loyalty_badge(
                lifetime_stamps=locked_cust.lifetime_stamps,
                stamps_balance=locked_cust.stamps_balance,
                stamps_required=program.stamps_required,
                available_rewards_count=avail_count,
            )
            body = _build_stamp_response(
                visit=existing_visit,
                customer=locked_cust,
                program=program,
                badge_info=badge_info,
                previous_badge=locked_cust.loyalty_badge,
                badge_upgraded=False,
                newly_unlocked_badges=[],
                first_reward=None,
                referral_bonus_awarded=False,
                already_stamped=True,
                cooldown_hours=salon.cooldown_hours,
                ref_time=existing_visit.stamped_at,
                salon=salon,
            )
            save_idempotent_response(salon.id, scope, idempotency_key, req_hash, 200, body)
            db.session.commit()
            return body, 200

        # Geofence check (performed before cooldown so out-of-range attempts return clear 403).
        if distance > radius:
            db.session.rollback()
            raise LoyaltyError(
                f"You appear to be {int(round(distance))} m away (must be within {radius} m of {salon.name}).",
                403,
                "out_of_range",
                extra={
                    "distance_meters": round(distance, 1),
                    "radius_meters": radius,
                    "salon_name": salon.name,
                },
            )

        # Cooldown check (default 20 hours between stamped visits).
        if salon.cooldown_hours > 0:
            cutoff = now - timedelta(hours=salon.cooldown_hours)
            recent = db.session.execute(
                select(Visit.stamped_at)
                .where(
                    Visit.customer_id == locked_cust.id,
                    Visit.salon_id == salon.id,
                    Visit.status == "stamped",
                    Visit.stamped_at >= cutoff,
                )
                .order_by(Visit.stamped_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            if recent is not None:
                db.session.rollback()
                eligible_at = recent + timedelta(hours=salon.cooldown_hours)
                raise LoyaltyError(
                    f"You already collected a stamp recently. Next stamp eligible after {eligible_at.isoformat()}.",
                    409,
                    "cooldown_active",
                    extra={
                        "next_eligible_at": eligible_at.isoformat(),
                        "timezone": salon.timezone,
                        "salon_name": salon.name,
                    },
                )

        prior_stamped_count = db.session.execute(
            select(func.count(Visit.id)).where(
                Visit.customer_id == locked_cust.id,
                Visit.salon_id == salon.id,
                Visit.status == "stamped",
            )
        ).scalar_one()

        visit = Visit(
            id=uuid.uuid4(),
            salon_id=salon.id,
            customer_id=locked_cust.id,
            daily_qr_id=daily.id,
            source="qr_scan",
            status="stamped",
            latitude=coords[0],
            longitude=coords[1],
            accuracy_meters=accuracy,
            distance_meters=distance,
            stamped_at=now,
            created_at=now,
        )
        db.session.add(visit)
        db.session.flush()

        unlocked_rewards, prev_badge, badge_upgraded, badge_info, newly_unlocked_badges = _apply_stamps(
            salon=salon,
            customer=locked_cust,
            program=program,
            visit_id=visit.id,
            delta=1,
            entry_type="visit_stamp",
            source_type="visit",
            now=now,
            metadata={
                "source": "qr_scan",
                "member_code": locked_cust.member_code,
                "distance_meters": round(distance, 1),
            },
        )
        if badge_upgraded:
            record_audit(
                "badge.upgraded",
                salon_id=salon.id,
                actor_type="customer",
                entity_type="customer",
                entity_id=locked_cust.id,
                metadata={
                    "member_code": locked_cust.member_code,
                    "previous_badge": prev_badge,
                    "loyalty_badge": badge_info["tier"],
                    "lifetime_stamps": locked_cust.lifetime_stamps,
                },
            )

        referral_bonus_awarded = False
        if (
            prior_stamped_count == 0
            and potential_referrer_id is not None
            and program.referral_bonus_stamps > 0
            and potential_referrer_id in locked_customers
        ):
            already_awarded = db.session.execute(
                select(ReferralAward.id).where(ReferralAward.referred_customer_id == locked_cust.id)
            ).first()
            if not already_awarded:
                referrer = locked_customers[potential_referrer_id]
                db.session.add(
                    ReferralAward(
                        salon_id=salon.id,
                        referrer_customer_id=referrer.id,
                        referred_customer_id=locked_cust.id,
                        source_visit_id=visit.id,
                        bonus_stamps=program.referral_bonus_stamps,
                        awarded_at=now,
                    )
                )
                ref_rewards, ref_prev_badge, ref_upgraded, ref_badge_info, _ = _apply_stamps(
                    salon=salon,
                    customer=referrer,
                    program=program,
                    visit_id=visit.id,
                    delta=program.referral_bonus_stamps,
                    entry_type="referral_bonus",
                    source_type="referral_bonus",
                    now=now,
                    metadata={"referred_customer_id": str(locked_cust.id), "referred_member_code": locked_cust.member_code},
                )
                if ref_upgraded:
                    record_audit(
                        "badge.upgraded",
                        salon_id=salon.id,
                        actor_type="system",
                        entity_type="customer",
                        entity_id=referrer.id,
                        metadata={
                            "member_code": referrer.member_code,
                            "previous_badge": ref_prev_badge,
                            "loyalty_badge": ref_badge_info["tier"],
                            "lifetime_stamps": referrer.lifetime_stamps,
                        },
                    )
                record_audit(
                    "referral.bonus_awarded",
                    salon_id=salon.id,
                    actor_type="system",
                    entity_type="customer",
                    entity_id=referrer.id,
                    metadata={
                        "member_code": referrer.member_code,
                        "referred_customer_id": str(locked_cust.id),
                        "referred_member_code": locked_cust.member_code,
                        "visit_id": str(visit.id),
                        "bonus_stamps": program.referral_bonus_stamps,
                        "loyalty_badge": ref_badge_info["tier"],
                        "referrer_reward_unlocked": bool(ref_rewards),
                    },
                )
                referral_bonus_awarded = True

        first_reward = unlocked_rewards[0] if unlocked_rewards else None
        record_audit(
            "visit.stamped",
            salon_id=salon.id,
            actor_type="customer",
            entity_type="visit",
            entity_id=visit.id,
            metadata={
                "customer_id": str(locked_cust.id),
                "member_code": locked_cust.member_code,
                "source": "qr_scan",
                "distance_meters": round(distance, 1),
                "accuracy_meters": round(accuracy, 1) if accuracy is not None else None,
                "stamps_balance": locked_cust.stamps_balance,
                "lifetime_stamps": locked_cust.lifetime_stamps,
                "loyalty_badge": badge_info["tier"],
                "reward_unlocked": bool(unlocked_rewards),
                "referral_bonus_awarded": referral_bonus_awarded,
            },
        )
        body = _build_stamp_response(
            visit=visit,
            customer=locked_cust,
            program=program,
            badge_info=badge_info,
            previous_badge=prev_badge,
            badge_upgraded=badge_upgraded,
            newly_unlocked_badges=newly_unlocked_badges,
            first_reward=first_reward,
            referral_bonus_awarded=referral_bonus_awarded,
            already_stamped=False,
            cooldown_hours=salon.cooldown_hours,
            ref_time=now,
            salon=salon,
        )
        save_idempotent_response(salon.id, scope, idempotency_key, req_hash, 200, body)
        db.session.commit()
        return body, 200
    except IntegrityError as exc:
        db.session.rollback()
        existing = db.session.execute(
            select(Visit).where(
                Visit.customer_id == customer.id,
                Visit.daily_qr_id == daily.id,
                Visit.status == "stamped",
            )
        ).scalar_one_or_none()
        if existing:
            locked_cust = db.session.get(Customer, customer.id)
            program = LoyaltyProgram.query.filter_by(salon_id=salon.id, is_active=True).first()
            badge_info = compute_loyalty_badge(
                lifetime_stamps=locked_cust.lifetime_stamps,
                stamps_balance=locked_cust.stamps_balance,
                stamps_required=program.stamps_required,
                available_rewards_count=_available_rewards_count(locked_cust.id, now),
            )
            return (
                _build_stamp_response(
                    visit=existing,
                    customer=locked_cust,
                    program=program,
                    badge_info=badge_info,
                    previous_badge=locked_cust.loyalty_badge,
                    badge_upgraded=False,
                    newly_unlocked_badges=[],
                    first_reward=None,
                    referral_bonus_awarded=False,
                    already_stamped=True,
                    cooldown_hours=salon.cooldown_hours,
                    ref_time=existing.stamped_at,
                    salon=salon,
                ),
                200,
            )
        raise LoyaltyError("Stamp conflict — please try again.", 409, "visit_conflict") from exc


def void_stamp_atomic(
    *,
    salon: Salon,
    staff,
    visit_id: uuid.UUID,
    reason: str,
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict, int]:
    """Owner voids a stamped visit, reversing dependent rewards, badges, and referral bonuses with full audit logs."""
    now = now_utc or utcnow()
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise LoyaltyError("A reason is required to void a stamp", 400, "reason_required")

    scope = f"visit.void:{visit_id}"
    req_hash = canonical_request_hash(scope, {"visit_id": str(visit_id), "reason": clean_reason})
    try:
        cached = lookup_idempotent_response(salon.id, scope, idempotency_key, req_hash)
        if cached is not None:
            return cached[0], cached[1]
    except IdempotencyConflictError as exc:
        raise LoyaltyError(str(exc), 409, "idempotency_conflict") from exc

    visit = db.session.execute(
        select(Visit).where(Visit.id == visit_id, Visit.salon_id == salon.id).with_for_update()
    ).scalar_one_or_none()
    if not visit:
        db.session.rollback()
        raise LoyaltyError("Check-in not found", 404, "visit_not_found")
    if visit.status != "stamped":
        db.session.rollback()
        raise LoyaltyError(f"Check-in is already {visit.status}", 409, "already_voided")

    ref_award = db.session.execute(
        select(ReferralAward).where(ReferralAward.source_visit_id == visit.id).with_for_update()
    ).scalar_one_or_none()

    lock_ids = [visit.customer_id]
    if ref_award and ref_award.referrer_customer_id != visit.customer_id:
        lock_ids.append(ref_award.referrer_customer_id)
    lock_ids.sort(key=lambda x: str(x))

    locked_customers = {
        c.id: c
        for c in db.session.execute(
            select(Customer)
            .where(Customer.id.in_(lock_ids), Customer.salon_id == salon.id)
            .order_by(Customer.id.asc())
            .with_for_update()
        ).scalars().all()
    }
    customer = locked_customers.get(visit.customer_id)
    program = db.session.execute(
        select(LoyaltyProgram)
        .where(LoyaltyProgram.salon_id == salon.id)
        .with_for_update()
    ).scalar_one_or_none()
    if not customer or not program:
        db.session.rollback()
        raise LoyaltyError("Associated customer or loyalty program not found", 409)

    visit.status = "voided"
    visit.voided_at = now
    visit.voided_by_staff_id = staff.id
    visit.void_reason = clean_reason[:255]

    cust_rev = _reverse_stamps(
        salon=salon,
        customer=customer,
        program=program,
        staff=staff,
        visit_id=visit.id,
        delta=1,
        reason=clean_reason,
        now=now,
        prefer_source_type="visit",
    )

    ref_rev = None
    if ref_award and ref_award.referrer_customer_id in locked_customers:
        referrer = locked_customers[ref_award.referrer_customer_id]
        bonus_n = ref_award.bonus_stamps
        db.session.delete(ref_award)
        ref_rev = _reverse_stamps(
            salon=salon,
            customer=referrer,
            program=program,
            staff=staff,
            visit_id=visit.id,
            delta=bonus_n,
            reason=f"Referred visit voided: {clean_reason}",
            now=now,
            prefer_source_type="referral_bonus",
        )
        record_audit(
            "referral.bonus_reversed",
            salon_id=salon.id,
            actor_staff_id=staff.id,
            actor_type="staff",
            entity_type="customer",
            entity_id=referrer.id,
            metadata={
                "member_code": referrer.member_code,
                "referred_customer_id": str(customer.id),
                "voided_visit_id": str(visit.id),
                "bonus_stamps_reversed": bonus_n,
                "voided_rewards": ref_rev["voided_rewards"],
                "revoked_badges": ref_rev["revoked_badges"],
            },
        )

    record_audit(
        "visit.voided",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="visit",
        entity_id=visit.id,
        metadata={
            "customer_id": str(customer.id),
            "member_code": customer.member_code,
            "reason": clean_reason[:255],
            "stamps_balance_after": cust_rev["stamps_balance"],
            "lifetime_stamps_after": cust_rev["lifetime_stamps"],
            "loyalty_badge_after": cust_rev["loyalty_badge"],
            "voided_rewards": cust_rev["voided_rewards"],
            "revoked_badges": cust_rev["revoked_badges"],
            "referral_reversed": bool(ref_rev),
        },
    )
    body = {
        "status": "voided",
        "visit_id": str(visit.id),
        "customer_id": str(customer.id),
        "member_code": customer.member_code,
        "reason": clean_reason[:255],
        "stamps_balance": cust_rev["stamps_balance"],
        "lifetime_stamps": cust_rev["lifetime_stamps"],
        "loyalty_badge": cust_rev["loyalty_badge"],
        "voided_rewards": cust_rev["voided_rewards"],
        "revoked_badges": cust_rev["revoked_badges"],
        "referral_reversed": bool(ref_rev),
        "referral_reversal_details": ref_rev,
    }
    save_idempotent_response(salon.id, scope, idempotency_key, req_hash, 200, body)
    db.session.commit()
    return body, 200


def redeem_reward_atomic(
    *,
    salon_id,
    staff,
    reward_id=None,
    redemption_code: str | None = None,
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict, int]:
    now = now_utc or utcnow()
    scope = f"reward.redeem:{reward_id or redemption_code}"
    req_hash = canonical_request_hash(
        scope,
        {"reward_id": str(reward_id) if reward_id else None, "redemption_code": redemption_code},
    )
    try:
        cached = lookup_idempotent_response(salon_id, scope, idempotency_key, req_hash)
        if cached is not None:
            return cached[0], cached[1]
    except IdempotencyConflictError as exc:
        raise LoyaltyError(str(exc), 409, "idempotency_conflict") from exc

    query = select(Reward).where(Reward.salon_id == salon_id)
    if reward_id is not None:
        query = query.where(Reward.id == reward_id)
    elif redemption_code:
        query = query.where(Reward.redemption_code == redemption_code.strip().upper())
    else:
        raise LoyaltyError("Reward ID or redemption code is required", 400)

    reward = db.session.execute(query.with_for_update()).scalar_one_or_none()
    if not reward:
        db.session.rollback()
        raise LoyaltyError("Reward not found", 404, "reward_not_found")
    if reward.status != "available":
        db.session.rollback()
        raise LoyaltyError(f"Reward is already {reward.status}", 409, "reward_unavailable")
    if reward.expires_at <= now:
        reward.status = "expired"
        record_audit(
            "reward.expired",
            salon_id=salon_id,
            actor_staff_id=staff.id,
            actor_type="staff",
            entity_type="reward",
            entity_id=reward.id,
            metadata={"redemption_code": reward.redemption_code},
        )
        db.session.commit()
        raise LoyaltyError("Reward has expired", 409, "reward_expired")

    reward.status = "redeemed"
    reward.redeemed_at = now
    reward.redeemed_by_staff_id = staff.id
    record_audit(
        "reward.redeemed",
        salon_id=salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="reward",
        entity_id=reward.id,
        metadata={
            "customer_id": str(reward.customer_id),
            "redemption_code": reward.redemption_code,
            "reward_name": reward.reward_name,
        },
    )
    body = {
        "status": "redeemed",
        "reward_id": str(reward.id),
        "reward_name": reward.reward_name,
        "redemption_code": reward.redemption_code,
        "redeemed_at": now.isoformat(),
    }
    save_idempotent_response(salon_id, scope, idempotency_key, req_hash, 200, body)
    db.session.commit()
    return body, 200


def void_or_reverse_reward_atomic(
    *,
    salon_id,
    staff,
    reward_id,
    reason: str,
    restore: bool = False,
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict, int]:
    now = now_utc or utcnow()
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise LoyaltyError("A reason is required to void or reverse a reward", 400, "reason_required")

    scope = f"reward.void:{reward_id}"
    req_hash = canonical_request_hash(
        scope, {"reward_id": str(reward_id), "reason": clean_reason, "restore": bool(restore)}
    )
    try:
        cached = lookup_idempotent_response(salon_id, scope, idempotency_key, req_hash)
        if cached is not None:
            return cached[0], cached[1]
    except IdempotencyConflictError as exc:
        raise LoyaltyError(str(exc), 409, "idempotency_conflict") from exc

    reward = db.session.execute(
        select(Reward).where(Reward.id == reward_id, Reward.salon_id == salon_id).with_for_update()
    ).scalar_one_or_none()
    if not reward:
        db.session.rollback()
        raise LoyaltyError("Reward not found", 404, "reward_not_found")

    previous_status = reward.status
    if restore:
        if reward.status != "redeemed":
            db.session.rollback()
            raise LoyaltyError("Only redeemed rewards can be reversed to available", 409, "invalid_reward_state")
        if reward.expires_at <= now:
            reward.status = "expired"
            db.session.commit()
            raise LoyaltyError("Cannot restore an expired reward", 409, "reward_expired")
        reward.status = "available"
        reward.redeemed_at = None
        reward.redeemed_by_staff_id = None
        event_type = "reward.reversed"
    else:
        if reward.status == "voided":
            db.session.rollback()
            raise LoyaltyError("Reward is already voided", 409, "already_voided")
        reward.status = "voided"
        reward.voided_at = now
        reward.voided_by_staff_id = staff.id
        reward.void_reason = clean_reason[:255]
        event_type = "reward.voided"

    record_audit(
        event_type,
        salon_id=salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="reward",
        entity_id=reward.id,
        metadata={
            "customer_id": str(reward.customer_id),
            "previous_status": previous_status,
            "new_status": reward.status,
            "reason": clean_reason[:255],
            "redemption_code": reward.redemption_code,
        },
    )
    body = {
        "status": reward.status,
        "previous_status": previous_status,
        "reward_id": str(reward.id),
        "reason": clean_reason[:255],
    }
    save_idempotent_response(salon_id, scope, idempotency_key, req_hash, 200, body)
    db.session.commit()
    return body, 200


def reissue_card_atomic(
    *,
    customer_id,
    salon_id,
    reason: str = "reissued",
    actor_staff=None,
    actor_type: str = "staff",
    idempotency_key: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict, int]:
    """Invalidate compromised member token, issue fresh opaque token, keep member_code, stamps & badges."""
    now = now_utc or utcnow()
    clean_reason = str(reason or "reissued").strip()[:160]
    scope = f"card.reissue:{customer_id}"
    req_hash = canonical_request_hash(scope, {"customer_id": str(customer_id), "reason": clean_reason})
    try:
        cached = lookup_idempotent_response(salon_id, scope, idempotency_key, req_hash)
        if cached is not None:
            return cached[0], cached[1]
    except IdempotencyConflictError as exc:
        raise LoyaltyError(str(exc), 409, "idempotency_conflict") from exc

    customer = db.session.execute(
        select(Customer)
        .where(Customer.id == customer_id, Customer.salon_id == salon_id)
        .with_for_update()
    ).scalar_one_or_none()
    if not customer:
        db.session.rollback()
        raise LoyaltyError("Customer not found", 404, "customer_not_found")

    old_hash = customer.member_token_hash
    old_version = customer.token_version
    new_raw = new_token(32)
    db.session.add(
        MemberTokenHistory(
            salon_id=salon_id,
            customer_id=customer.id,
            token_hash=old_hash,
            token_version=old_version,
            revoked_reason=clean_reason,
            reissued_by_staff_id=actor_staff.id if actor_staff else None,
            revoked_at=now,
        )
    )
    customer.member_token_hash = token_hash(new_raw)
    customer.token_version = old_version + 1

    record_audit(
        "card.reissued",
        salon_id=salon_id,
        actor_staff_id=actor_staff.id if actor_staff else None,
        actor_type=actor_type,
        entity_type="customer",
        entity_id=customer.id,
        metadata={
            "member_code": customer.member_code,
            "previous_token_version": old_version,
            "new_token_version": customer.token_version,
            "reason": clean_reason,
        },
    )
    body = {
        "customer_id": str(customer.id),
        "member_code": customer.member_code,
        "loyalty_badge": customer.loyalty_badge,
        "token": new_raw,
        "token_version": customer.token_version,
        "stamps_preserved": customer.stamps_balance,
    }
    save_idempotent_response(salon_id, scope, idempotency_key, req_hash, 200, body)
    db.session.commit()
    return body, 200
