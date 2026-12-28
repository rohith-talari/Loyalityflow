"""LoyaltyFlow Flask application factory."""
from flask import Flask, jsonify
from flask_cors import CORS
from redis import Redis
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix
from .celery_app import make_celery
from .config import Config
from .extensions import db, migrate
from .logging_utils import configure_logging


def create_app(config_override: dict | None = None, *, redis_client=None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if config_override:
        app.config.update(config_override)
    if (
        str(app.config.get("SQLALCHEMY_DATABASE_URI", "")).startswith("sqlite")
        and not (config_override and "SQLALCHEMY_ENGINE_OPTIONS" in config_override)
    ):
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {}

    # Reject wildcard origins when credentials are enabled.
    origins = app.config.get("FRONTEND_ORIGINS", [])
    if "*" in origins:
        raise ValueError("Wildcard '*' is forbidden in FRONTEND_ORIGINS")
    if not app.config.get("TESTING"):
        Config.validate_for_runtime(app.config)

    if app.config.get("TRUST_PROXY_COUNT", 0) > 0:
        count = app.config["TRUST_PROXY_COUNT"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=count, x_proto=count, x_host=count)

    configure_logging(app)
    db.init_app(app)
    migrate.init_app(app, db)

    from .db_rls import register_rls_hooks, verify_rls_db_role

    register_rls_hooks(app)
    if not app.config.get("TESTING") and not app.config.get("_MIGRATION_MODE"):
        with app.app_context():
            verify_rls_db_role(db.engine)

    CORS(
        app,
        resources={r"/api/*": {"origins": origins}},
        supports_credentials=True,
        allow_headers=["Content-Type", "Authorization", "X-CSRF-Token", "Idempotency-Key", "X-Request-Id", "X-Salon-Session"],
        expose_headers=["X-Request-Id", "Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"],
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )

    if redis_client is not None:
        app.extensions["redis"] = redis_client
    else:
        app.extensions["redis"] = Redis.from_url(
            app.config["REDIS_URL"],
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )

    # Ensure models are imported before migrations/create_all.
    from . import models  # noqa: F401
    from .auth import auth
    from .cli import cli_bp
    from .customer_auth import customer_auth
    from .growth import growth
    from .host_admin import host_admin
    from .host_admin_ops import host_ops
    from .referrals import referrals
    from .routes import api
    from .subscriptions import subscriptions

    app.register_blueprint(api)
    app.register_blueprint(growth)
    app.register_blueprint(auth)
    app.register_blueprint(referrals)
    app.register_blueprint(customer_auth)
    app.register_blueprint(subscriptions)
    app.register_blueprint(host_admin)
    app.register_blueprint(host_ops)
    from .menu import menu
    app.register_blueprint(menu)
    from .push_routes import push_bp
    app.register_blueprint(push_bp)
    from .tracking import tracking
    app.register_blueprint(tracking)
    app.register_blueprint(cli_bp)
    app.extensions["celery"] = make_celery(app)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.get("/ready")
    def ready():
        checks = {}
        ok = True
        try:
            db.session.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as exc:
            checks["database"] = f"error: {exc.__class__.__name__}"
            ok = False
        try:
            app.extensions["redis"].ping()
            checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"error: {exc.__class__.__name__}"
            ok = False
        return jsonify({"status": "ready" if ok else "degraded", "checks": checks}), (200 if ok else 503)

    @app.errorhandler(404)
    def handle_404(_err):
        return jsonify({"error": "Not found"}), 404

    @app.errorhandler(413)
    def handle_413(_err):
        return jsonify({"error": "Request body too large"}), 413

    @app.errorhandler(500)
    def handle_500(_err):
        db.session.rollback()
        app.logger.exception("unhandled_server_error")
        return jsonify({"error": "Internal server error"}), 500

    return app
