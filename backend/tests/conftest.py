"""Pytest fixtures for LoyaltyFlow unit and integration tests."""
import os
import tempfile
import fakeredis
import pytest
from app import create_app
from app.extensions import db
from app.models import LoyaltyProgram, Salon, Staff, StaffCredential
from app.security import hash_password


@pytest.fixture()
def app():
    db_url = os.environ.get("TEST_DATABASE_URL")
    temp_file = None
    if not db_url:
        fd, temp_file = tempfile.mkstemp(prefix="lf_test_", suffix=".db")
        os.close(fd)
        db_url = f"sqlite:///{temp_file}"

    fake_redis = fakeredis.FakeRedis(decode_responses=True)
    application = create_app(
        {
            "ENV": "testing",
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-at-least-32-characters-long!!",
            "JWT_SECRET_KEY": "test-jwt-secret-key-at-least-32-characters-long!!",
            "SQLALCHEMY_DATABASE_URI": db_url,
            "COOKIE_SECURE": False,
            "FRONTEND_ORIGINS": ["http://localhost:3000"],
            "PUBLIC_FRONTEND_BASE_URL": "http://localhost:3000",
            "PUBLIC_CUSTOMER_BASE_URL": "http://localhost:3000",
            "PUBLIC_API_BASE_URL": "http://localhost:5000",
            "OPT_OUT_WEBHOOK_SECRET": "test-webhook-secret",
            "ALLOW_PUBLIC_SALON_SIGNUP": True,
            "RATE_LIMIT_ENABLED": True,
        },
        redis_client=fake_redis,
    )
    with application.app_context():
        if db.engine.dialect.name == "postgresql":
            from flask_migrate import downgrade as alembic_downgrade, upgrade as alembic_upgrade
            alembic_upgrade()
            yield application
            db.session.remove()
            alembic_downgrade(revision="base")
        else:
            db.create_all()
            yield application
            db.session.remove()
            db.drop_all()
        db.engine.dispose()

    if temp_file and os.path.exists(temp_file):
        os.remove(temp_file)


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def make_salon(app):
    def _make(
        name="Sharp Studio",
        timezone="Asia/Kolkata",
        stamps_required=8,
        reward_name="Free service",
        cooldown_hours=20,
        latitude=12.9716,
        longitude=77.5946,
        geofence_radius_meters=100,
        referral_bonus_stamps=1,
        reward_validity_days=30,
        winback_days=45,
    ):
        salon = Salon(
            name=name,
            timezone=timezone,
            cooldown_hours=cooldown_hours,
            latitude=latitude,
            longitude=longitude,
            geofence_radius_meters=geofence_radius_meters,
            winback_days=winback_days,
        )
        db.session.add(salon)
        db.session.flush()
        program = LoyaltyProgram(
            salon_id=salon.id,
            stamps_required=stamps_required,
            reward_name=reward_name,
            reward_validity_days=reward_validity_days,
            referral_bonus_stamps=referral_bonus_stamps,
        )
        db.session.add(program)
        db.session.commit()
        return salon, program

    return _make


@pytest.fixture()
def make_staff(app):
    def _make(email, password="StrongPassword123!", role="owner", salon=None):
        staff = Staff(
            salon_id=None if role == "platform_admin" else salon.id,
            email=email.lower(),
            full_name=role.title(),
            role=role,
            is_active=True,
        )
        db.session.add(staff)
        db.session.flush()
        db.session.add(
            StaffCredential(
                staff_id=staff.id,
                salon_id=staff.salon_id,
                email=email.lower(),
                password_hash=hash_password(password),
            )
        )
        db.session.commit()
        return staff

    return _make


@pytest.fixture()
def bearer_headers(client):
    def _login(email, password="StrongPassword123!"):
        resp = client.post("/api/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200, resp.get_json()
        token = resp.get_json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return _login


@pytest.fixture()
def join_customer(app):
    """Seed a legacy unverified card-holder row directly via ORM (since public /join is disabled with 410)."""
    def _join(salon_id, name="Priya", email="priya@example.com", **extra):
        from datetime import date
        from app.models import AuditLog, ConsentRecord, Customer, CustomerBadge, CustomerProfile, Salon, utcnow
        from app.member_qr import generate_member_code
        from app.security import new_referral_code, new_token, token_hash

        salon = db.session.get(Salon, salon_id)
        norm_email = email.strip().lower()
        now = utcnow()
        token = new_token(32)
        member_code = generate_member_code(salon.name)
        while Customer.query.filter_by(member_code=member_code).first():
            member_code = generate_member_code(salon.name)

        referrer = None
        ref_in = str(extra.get("ref") or "").strip().upper()
        if ref_in:
            cand = CustomerProfile.query.filter_by(salon_id=salon.id, referral_code=ref_in).first()
            if cand and cand.email != norm_email:
                referrer = cand

        cust = Customer(
            salon_id=salon.id,
            account_id=None,  # Deliberately unlinked legacy row
            member_code=member_code,
            display_name=name,
            member_token_hash=token_hash(token),
            stamps_balance=0,
            lifetime_stamps=0,
            loyalty_badge="Bronze",
        )
        db.session.add(cust)
        db.session.flush()

        ref_code = new_referral_code(8)
        while CustomerProfile.query.filter_by(referral_code=ref_code).first():
            ref_code = new_referral_code(8)

        bday = extra.get("birthday")
        if isinstance(bday, str) and bday:
            bday = date.fromisoformat(bday)

        db.session.add(
            CustomerProfile(
                customer_id=cust.id,
                salon_id=salon.id,
                account_id=None,
                email=norm_email,
                phone=extra.get("phone"),
                birthday=bday,
                marketing_ok=extra.get("marketing_ok") is True,
                sms_ok=extra.get("sms_ok") is True,
                terms_accepted_at=now,
                email_verified_at=None,
                privacy_version=salon.privacy_policy_version,
                referral_code=ref_code,
                referred_by=referrer.customer_id if referrer else None,
            )
        )
        db.session.add(CustomerBadge(customer_id=cust.id, salon_id=salon.id, badge="Bronze", unlocked_at=now))
        db.session.add(
            ConsentRecord(
                salon_id=salon.id,
                customer_id=cust.id,
                channel="email",
                purpose="marketing",
                action="opt_in" if extra.get("marketing_ok") is True else "opt_out",
                source="legacy_seed",
                policy_version=salon.privacy_policy_version,
                created_at=now,
            )
        )
        db.session.add(
            AuditLog(
                salon_id=salon.id,
                actor_type="customer",
                event_type="customer.joined",
                entity_type="customer",
                entity_id=cust.id,
                metadata_json={"member_code": cust.member_code, "source": "legacy_seed"},
                created_at=now,
            )
        )
        db.session.commit()
        return {
            "customer_id": str(cust.id),
            "member_code": cust.member_code,
            "loyalty_badge": cust.loyalty_badge,
            "token": token,
            "card_url": f"http://localhost:3000/card#{token}",
            "referral_code": ref_code,
        }

    return _join


@pytest.fixture()
def customer_headers(app):
    def _auth(salon_id, name="Priya", email="priya@example.com", **extra):
        from unittest.mock import patch

        c = app.test_client()
        codes = []
        with patch("app.customer_auth.send_otp_email", side_effect=lambda **kw: (codes.append(kw["code"]), True)[1]):
            r1 = c.post(
                "/api/customer/auth/signup/request-code",
                json={
                    "salon_id": str(salon_id),
                    "name": name,
                    "email": email,
                    "phone": "+919876543210",
                    "birthday": "1996-05-15",
                    "terms_accepted": True,
                    **extra,
                },
            )
            assert r1.status_code == 200, r1.get_json()
            r2 = c.post(
                "/api/customer/auth/verify-code",
                json={"salon_id": str(salon_id), "email": email, "code": codes[0], "purpose": "signup"},
            )
            assert r2.status_code == 201, r2.get_json()
            data = r2.get_json()
        return {"Authorization": f"Bearer {data['access_token']}"}, data["customer"]

    return _auth
