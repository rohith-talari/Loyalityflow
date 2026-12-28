"""Application configuration with strict production defaults."""
import hashlib
import os
import re
from urllib.parse import urlparse


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _origins(raw: str) -> list[str]:
    origins = [x.strip().rstrip("/") for x in raw.split(",") if x.strip()]
    if "*" in origins:
        raise ValueError("Wildcard '*' is forbidden in FRONTEND_ORIGINS when credentials are enabled")
    return origins


class Config:
    ENV = os.environ.get("APP_ENV", os.environ.get("FLASK_ENV", "development")).lower()
    TESTING = False

    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-this-secret-minimum-32-chars!!")
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or hashlib.sha256(
        f"loyaltyflow-jwt:{SECRET_KEY}".encode("utf-8")
    ).hexdigest()
    JWT_ISSUER = os.environ.get("JWT_ISSUER", "loyaltyflow-api")
    JWT_AUDIENCE = os.environ.get("JWT_AUDIENCE", "loyaltyflow-staff")
    JWT_ACCESS_TTL_SECONDS = _int("JWT_ACCESS_TTL_SECONDS", 900)  # 15 minutes
    JWT_REFRESH_TTL_SECONDS = _int("JWT_REFRESH_TTL_SECONDS", 604800)  # 7 days (standard login)
    OWNER_REMEMBER_TTL_SECONDS = _int("OWNER_REMEMBER_TTL_SECONDS", 365 * 86400)  # 1 year until logout
    OWNER_REVERIFY_SECONDS = _int("OWNER_REVERIFY_SECONDS", 10 * 86400)  # Re-verify every 10 days
    JWT_ACCESS_COOKIE_NAME = os.environ.get("JWT_ACCESS_COOKIE_NAME", "lf_access")
    JWT_REFRESH_COOKIE_NAME = os.environ.get("JWT_REFRESH_COOKIE_NAME", "lf_refresh")
    CSRF_COOKIE_NAME = os.environ.get("CSRF_COOKIE_NAME", "lf_csrf")
    COOKIE_SECURE = _bool("COOKIE_SECURE", ENV == "production")
    COOKIE_SAMESITE = os.environ.get("COOKIE_SAMESITE", "Lax")
    COOKIE_DOMAIN = os.environ.get("COOKIE_DOMAIN") or None

    # Separate customer session cookies & OTP auth (completely isolated from staff/owner cookies)
    CUSTOMER_JWT_AUDIENCE = os.environ.get("CUSTOMER_JWT_AUDIENCE", "loyaltyflow-customer")
    CUSTOMER_ACCESS_COOKIE_NAME = os.environ.get("CUSTOMER_ACCESS_COOKIE_NAME", "lfc_access")
    CUSTOMER_REFRESH_COOKIE_NAME = os.environ.get("CUSTOMER_REFRESH_COOKIE_NAME", "lfc_refresh")
    CUSTOMER_CSRF_COOKIE_NAME = os.environ.get("CUSTOMER_CSRF_COOKIE_NAME", "lfc_csrf")
    CUSTOMER_OTP_TTL_SECONDS = _int("CUSTOMER_OTP_TTL_SECONDS", 600)
    CUSTOMER_OTP_MAX_ATTEMPTS = _int("CUSTOMER_OTP_MAX_ATTEMPTS", 5)
    CUSTOMER_OTP_RESEND_SECONDS = _int("CUSTOMER_OTP_RESEND_SECONDS", 60)
    DEV_LOG_OTP = _bool("DEV_LOG_OTP", False)

    # Optional OIDC configuration stub (off by default; self-contained JWT is primary).
    OIDC_ENABLED = _bool("OIDC_ENABLED", False)
    OIDC_ISSUER = os.environ.get("OIDC_ISSUER", "")
    OIDC_CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "")
    OIDC_CLIENT_SECRET = os.environ.get("OIDC_CLIENT_SECRET", "")
    OIDC_REDIRECT_URI = os.environ.get("OIDC_REDIRECT_URI", "")
    OIDC_JWKS_URL = os.environ.get("OIDC_JWKS_URL", "")
    OIDC_AUDIENCE = os.environ.get("OIDC_AUDIENCE", "")

    # Public salon self-registration is disabled in production; use platform_admin provisioning.
    ALLOW_PUBLIC_SALON_SIGNUP = _bool("ALLOW_PUBLIC_SALON_SIGNUP", ENV == "development")

    SQLALCHEMY_DATABASE_URI = re.sub(
        r"^postgres(ql)?://",
        "postgresql+psycopg://",
        os.environ.get("DATABASE_URL", "postgresql+psycopg://loyalty:change-me@localhost:5432/loyaltyflow"),
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = (
        {
            "pool_pre_ping": _bool("DB_POOL_PRE_PING", True),
            "pool_size": _int("DB_POOL_SIZE", 5),
            "max_overflow": _int("DB_MAX_OVERFLOW", 5),
            "pool_timeout": _int("DB_POOL_TIMEOUT", 10),
            "pool_recycle": _int("DB_POOL_RECYCLE_SECONDS", 240),
            # prepare_threshold=0 keeps psycopg3 compatible with Neon/PgBouncer transaction pooling + SET LOCAL RLS.
            "connect_args": {"connect_timeout": _int("DB_CONNECT_TIMEOUT", 5), "prepare_threshold": 0},
        }
        if not SQLALCHEMY_DATABASE_URI.startswith("sqlite")
        else {}
    )

    REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", REDIS_URL)
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", REDIS_URL)
    CELERY_BEAT_SCHEDULE_FILENAME = os.environ.get("CELERY_BEAT_SCHEDULE_FILENAME", "/tmp/celerybeat-schedule")

    _VERCEL = _bool("VERCEL", False)
    _VERCEL_HOST = (os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") or os.environ.get("VERCEL_URL") or "").strip().rstrip("/")
    _VERCEL_ORIGIN = f"https://{_VERCEL_HOST}" if (_VERCEL and _VERCEL_HOST and "://" not in _VERCEL_HOST) else ""

    PUBLIC_FRONTEND_BASE_URL = (os.environ.get("PUBLIC_FRONTEND_BASE_URL") or _VERCEL_ORIGIN).rstrip("/")
    PUBLIC_CUSTOMER_BASE_URL = (
        os.environ.get("PUBLIC_CUSTOMER_BASE_URL") or PUBLIC_FRONTEND_BASE_URL
    ).rstrip("/")
    PUBLIC_OWNER_BASE_URL = (
        os.environ.get("PUBLIC_OWNER_BASE_URL")
        or (f"{PUBLIC_FRONTEND_BASE_URL}/owner" if (_VERCEL and PUBLIC_FRONTEND_BASE_URL) else PUBLIC_FRONTEND_BASE_URL)
    ).rstrip("/")
    PUBLIC_API_BASE_URL = (os.environ.get("PUBLIC_API_BASE_URL") or _VERCEL_ORIGIN).rstrip("/")
    FRONTEND_ORIGINS = _origins(
        os.environ.get("FRONTEND_ORIGINS") or (_VERCEL_ORIGIN if _VERCEL_ORIGIN else "http://localhost:3000")
    )
    HOST_ADMIN_ORIGIN = os.environ.get("HOST_ADMIN_ORIGIN", "").strip().rstrip("/")
    if HOST_ADMIN_ORIGIN and HOST_ADMIN_ORIGIN not in FRONTEND_ORIGINS:
        FRONTEND_ORIGINS = [*FRONTEND_ORIGINS, HOST_ADMIN_ORIGIN]

    # Isolated Host Admin (single login, TOTP 2FA, short sessions)
    HOST_ADMIN_JWT_AUDIENCE = os.environ.get("HOST_ADMIN_JWT_AUDIENCE", "loyaltyflow-host-admin")
    HOST_ADMIN_ACCESS_TTL_SECONDS = _int("HOST_ADMIN_ACCESS_TTL_SECONDS", 900)  # 15 minutes
    HOST_ADMIN_SESSION_TTL_SECONDS = _int("HOST_ADMIN_SESSION_TTL_SECONDS", 7200)  # 2 hours max
    HOST_ADMIN_TOTP_KEY = os.environ.get("HOST_ADMIN_TOTP_KEY", "").strip()

    # Subscriptions & Razorpay Orders API (owners only — never charged to customers)
    PREMIUM_PRICE_PAISE = _int("PREMIUM_PRICE_PAISE", 49900)  # ₹499 default
    PREMIUM_PERIOD_DAYS = _int("PREMIUM_PERIOD_DAYS", 30)
    RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "").strip()

    PENDING_SESSION_SECONDS = _int("PENDING_SESSION_SECONDS", 60)
    SALON_QR_TTL_MINUTES = _int(
        "SALON_QR_TTL_MINUTES",
        _int("DAILY_QR_ROTATION_MINUTES", 60),
    )
    DAILY_QR_ROTATION_MINUTES = SALON_QR_TTL_MINUTES
    VISIT_COOLDOWN_HOURS = _int("VISIT_COOLDOWN_HOURS", 20)
    MAX_SCAN_ACCURACY_METERS = _int("MAX_SCAN_ACCURACY_METERS", 150)
    DEFAULT_STAMPS_REQUIRED = _int("DEFAULT_STAMPS_REQUIRED", 8)
    DEFAULT_REWARD_VALIDITY_DAYS = _int("DEFAULT_REWARD_VALIDITY_DAYS", 30)
    DEFAULT_REFERRAL_BONUS_STAMPS = _int("DEFAULT_REFERRAL_BONUS_STAMPS", 1)
    WINBACK_DAYS = _int("WINBACK_DAYS", 45)
    IDEMPOTENCY_TTL_HOURS = _int("IDEMPOTENCY_TTL_HOURS", 24)
    DAILY_QR_CACHE_TTL_SECONDS = _int(
        "DAILY_QR_CACHE_TTL_SECONDS",
        max(SALON_QR_TTL_MINUTES * 60 * 2, 3600),
    )

    # Email provider interface (Brevo HTTPS API primary, SMTP optional, dev-log strictly local dev)
    EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "").strip().lower()
    BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
    BREVO_API_URL = os.environ.get("BREVO_API_URL", "https://api.brevo.com/v3/smtp/email").strip()
    EMAIL_FROM = os.environ.get("EMAIL_FROM", os.environ.get("SMTP_FROM", "no-reply@loyaltyflow.local")).strip()
    EMAIL_FROM_NAME = os.environ.get("EMAIL_FROM_NAME", os.environ.get("SMTP_FROM_NAME", "LoyaltyFlow")).strip()
    EMAIL_DAILY_GLOBAL_LIMIT = _int("EMAIL_DAILY_GLOBAL_LIMIT", 300)
    EMAIL_OTP_RESERVED_DAILY = _int("EMAIL_OTP_RESERVED_DAILY", 100)
    SMS_DAILY_GLOBAL_LIMIT = _int("SMS_DAILY_GLOBAL_LIMIT", 200)
    SMS_OTP_RESERVED_DAILY = _int("SMS_OTP_RESERVED_DAILY", 50)

    # Web Push (VAPID keys kept strictly in environment variables — never stored in DB)
    VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "").strip()
    DEFAULT_MONTHLY_PUSH_LIMIT = _int("DEFAULT_MONTHLY_PUSH_LIMIT", 200)

    # Amazon SES v2 HTTPS API (keys strictly from env vars — never stored in DB)
    AWS_ACCESS_KEY_ID = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
    AWS_SECRET_ACCESS_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    AWS_SESSION_TOKEN = os.environ.get("AWS_SESSION_TOKEN", "").strip()
    AWS_SES_REGION = os.environ.get("AWS_SES_REGION", "ap-south-1").strip()

    # Audit retention & off-server encrypted backups (keys strictly from env vars)
    AUDIT_RETENTION_DAYS = _int("AUDIT_RETENTION_DAYS", 365)

    # Optional SMTP fallback settings
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = _int("SMTP_PORT", 587)
    SMTP_USE_TLS = _bool("SMTP_USE_TLS", True)
    SMTP_USE_SSL = _bool("SMTP_USE_SSL", False)
    SMTP_FROM = os.environ.get("SMTP_FROM", "no-reply@loyaltyflow.local")
    SMTP_FROM_NAME = os.environ.get("SMTP_FROM_NAME", "LoyaltyFlow")
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")

    # SMS delivery (Brevo Transactional SMS API, Twilio REST API, generic webhook, or local dev console logging)
    SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "").strip().lower()
    DEFAULT_SMS_COUNTRY_CODE = os.environ.get("DEFAULT_SMS_COUNTRY_CODE", "+91").strip()
    BREVO_SMS_ENABLED = _bool("BREVO_SMS_ENABLED", False)
    BREVO_SMS_API_URL = os.environ.get(
        "BREVO_SMS_API_URL", "https://api.brevo.com/v3/transactionalSMS/send"
    ).strip()
    BREVO_SMS_SENDER = os.environ.get("BREVO_SMS_SENDER", "LoyaltyFlow").strip()
    TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
    TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
    TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER", "")
    SMS_WEBHOOK_URL = os.environ.get("SMS_WEBHOOK_URL", "")
    SMS_WEBHOOK_TOKEN = os.environ.get("SMS_WEBHOOK_TOKEN", "")
    DEV_LOG_SMS = _bool("DEV_LOG_SMS", False)

    # Menu photo -> structured template extraction (Gemini Vision if key set; Tesseract OCR fallback)
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    MENU_OCR_ENABLED = _bool("MENU_OCR_ENABLED", True)

    # Inbound STOP / opt-out webhook HMAC-SHA256 verification secret
    OPT_OUT_WEBHOOK_SECRET = os.environ.get("OPT_OUT_WEBHOOK_SECRET", "")

    # Rate limiting
    RATE_LIMIT_ENABLED = _bool("RATE_LIMIT_ENABLED", True)

    # Modular wallet pass adapters (disabled by default; opaque member token remains default)
    WALLET_PASSES_ENABLED = _bool("WALLET_PASSES_ENABLED", False)
    GOOGLE_WALLET_ENABLED = _bool("GOOGLE_WALLET_ENABLED", False)
    GOOGLE_WALLET_ISSUER_ID = os.environ.get("GOOGLE_WALLET_ISSUER_ID", "")
    GOOGLE_WALLET_KEY_FILE = os.environ.get("GOOGLE_WALLET_KEY_FILE", "")
    GOOGLE_WALLET_KEY_JSON = os.environ.get("GOOGLE_WALLET_KEY_JSON", "")
    APPLE_WALLET_ENABLED = _bool("APPLE_WALLET_ENABLED", False)
    APPLE_WALLET_PASS_TYPE_ID = os.environ.get("APPLE_WALLET_PASS_TYPE_ID", "")
    APPLE_WALLET_TEAM_ID = os.environ.get("APPLE_WALLET_TEAM_ID", "")
    APPLE_WALLET_CERT_FILE = os.environ.get("APPLE_WALLET_CERT_FILE", "")
    APPLE_WALLET_KEY_FILE = os.environ.get("APPLE_WALLET_KEY_FILE", "")
    APPLE_WALLET_KEY_PASSWORD = os.environ.get("APPLE_WALLET_KEY_PASSWORD", "")
    APPLE_WALLET_WWDR_CERT_FILE = os.environ.get("APPLE_WALLET_WWDR_CERT_FILE", "")
    APPLE_WALLET_ORG_NAME = os.environ.get("APPLE_WALLET_ORG_NAME", "LoyaltyFlow")

    # Logging & reverse proxy
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
    TRUST_PROXY_COUNT = _int("TRUST_PROXY_COUNT", 1 if _VERCEL else 0)
    # Vercel Serverless Functions enforce a 4.5 MB request body limit.
    MAX_CONTENT_LENGTH = (4 if _VERCEL else 8) * 1024 * 1024

    @classmethod
    def validate_for_runtime(cls, app_config) -> None:
        env = app_config.get("ENV", "development")
        secret = str(app_config.get("SECRET_KEY", ""))
        jwt_secret = str(app_config.get("JWT_SECRET_KEY", ""))
        if env == "production":
            weak_prefixes = ("dev-only", "replace-with", "change-me")
            if len(secret) < 32 or secret.startswith(weak_prefixes):
                raise RuntimeError("SECRET_KEY must be set to at least 32 random characters in production")
            if len(jwt_secret) < 32 or jwt_secret.startswith(weak_prefixes):
                raise RuntimeError("JWT_SECRET_KEY must be set to at least 32 random characters in production")
            if not app_config.get("COOKIE_SECURE", True):
                raise RuntimeError("COOKIE_SECURE must be true in production")
            for origin in app_config.get("FRONTEND_ORIGINS", []):
                if not origin.startswith("https://"):
                    raise RuntimeError(f"Production FRONTEND_ORIGINS must use https:// (got {origin})")
            cust_url = str(app_config.get("PUBLIC_CUSTOMER_BASE_URL") or "").strip().rstrip("/")
            if not cust_url or not cust_url.startswith("https://"):
                raise RuntimeError("PUBLIC_CUSTOMER_BASE_URL must be set to an https:// URL in production")
            cust_host = (urlparse(cust_url).hostname or "").lower()
            if cust_host in {"localhost", "127.0.0.1", "::1"}:
                raise RuntimeError("PUBLIC_CUSTOMER_BASE_URL must not point to localhost in production")
            if app_config.get("DEV_LOG_OTP"):
                raise RuntimeError("DEV_LOG_OTP must be false in production")
            provider = str(app_config.get("EMAIL_PROVIDER") or "").strip().lower()
            if not provider:
                provider = "brevo" if app_config.get("BREVO_API_KEY") or not app_config.get("SMTP_HOST") else "smtp"
            sender = str(app_config.get("EMAIL_FROM") or app_config.get("SMTP_FROM") or "").strip()
            if provider == "dev":
                raise RuntimeError("EMAIL_PROVIDER=dev is forbidden in production")
            if not sender or sender.endswith(".local"):
                raise RuntimeError("EMAIL_FROM must be set to a verified sender address in production")
            if provider == "brevo" and not str(app_config.get("BREVO_API_KEY") or "").strip():
                raise RuntimeError("BREVO_API_KEY must be set in production when EMAIL_PROVIDER=brevo")
            if provider == "ses" and (
                not str(app_config.get("AWS_ACCESS_KEY_ID") or "").strip()
                or not str(app_config.get("AWS_SECRET_ACCESS_KEY") or "").strip()
            ):
                raise RuntimeError("AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must be set when EMAIL_PROVIDER=ses")
            if provider == "smtp" and not str(app_config.get("SMTP_HOST") or "").strip():
                raise RuntimeError("SMTP_HOST must be set in production when EMAIL_PROVIDER=smtp")
