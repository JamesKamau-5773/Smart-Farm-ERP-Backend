from flask import Flask, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_bcrypt import Bcrypt
from flask_jwt_extended import JWTManager
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from config import Config, assert_safe_runtime_environment
from flask_cors import CORS

from app.celery_utils import make_celery
db = SQLAlchemy()
bcrypt = Bcrypt()
jwt = JWTManager()
limiter = Limiter(key_func=get_remote_address, strategy="fixed-window")
migrate = Migrate()
celery = None  # Initialised by create_app(); imported by app.tasks.*

def create_app(config_class=Config):
    assert_safe_runtime_environment()
    app = Flask(__name__)
    app.config.from_object(config_class)

    # One logger (JSON lines with a request id) and optional Sentry, before anything can log.
    from app.utils.logging_setup import configure_logging
    from app.utils.monitoring import init_monitoring
    configure_logging(app)
    init_monitoring(app)

    # Behind Render's proxies REMOTE_ADDR is an internal address; use the visitor's.
    from app.utils import client_ip
    client_ip.install(app)

    # Override the default rate-limiter key_func to use our tenant-based one.
    # This is done inside create_app to avoid circular imports at the top level.
    from app.utils.rate_limiting import tenant_based_key_func
    limiter.key_func = tenant_based_key_func

    # Initialize Plugins
    db.init_app(app)
    bcrypt.init_app(app)
    jwt.init_app(app)
    limiter.init_app(app)
    migrate.init_app(app, db)

    # Use the configured allowlist and include the production frontend origins.
    # www.maziwasmart.co.ke is the origin used by the current login page.
    cors_origins = set(app.config.get('CORS_ALLOWED_ORIGINS', ()))
    cors_origins.update({
        "https://www.maziwasmart.co.ke",
        "https://maziwasmart.co.ke",
        "https://jivu-smart-dairy-system.vercel.app",
        "http://localhost:3000",
        "http://localhost:5173",
    })
    # Headers the browser may read on cross-origin responses: the frontend's wait countdown reads
    # Retry-After on a 429, support reports quote X-Request-ID, and downloads (report exports) take
    # their filename from Content-Disposition. X-RateLimit-* stay unexposed.
    from app.utils.logging_setup import REQUEST_ID_HEADER
    CORS(app, supports_credentials=True, origins=sorted(cors_origins),
         expose_headers=['Retry-After', REQUEST_ID_HEADER, 'Content-Disposition'])

    global celery
    celery = make_celery(app)

    @app.after_request
    def add_security_headers(response):
        # Baseline hardening for browser responses.
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        response.headers.setdefault('Permissions-Policy', 'geolocation=(), microphone=(), camera=()')
        response.headers.setdefault('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'self'")
        return response

    # Register the middleware
    from app.middleware import (
        begin_idempotent_request,
        enforce_demo_read_only,
        enforce_page_access,
        enforce_phone_verification,
        enforce_platform_session,
        enforce_required_password_reset,
        enforce_subscription_read_only,
        finish_request,
        set_tenant_context,
    )
    from app.utils.context import check_tenant_header
    app.before_request(set_tenant_context)
    app.before_request(check_tenant_header)
    app.before_request(enforce_demo_read_only)
    app.before_request(enforce_platform_session)
    app.before_request(enforce_required_password_reset)
    app.before_request(enforce_phone_verification)
    app.before_request(enforce_page_access)
    app.before_request(enforce_subscription_read_only)
    app.before_request(begin_idempotent_request)
    app.after_request(finish_request)


    # --- Model Imports for Alembic Autodiscovery ---
    # These imports are necessary for Flask-Migrate to detect all model
    # classes and generate correct migration scripts. By importing the modules
    # here, we ensure all model classes are registered with SQLAlchemy's metadata.
    # We import model classes directly from their modules to avoid circular dependencies.
    from app.models.user import User
    from app.models.user import RevokedToken
    from app.models.auth import AccountDataIssue, SocialAccount, VerificationChallenge
    from app.models.account_invitation import AccountInvitation
    from app.models.finance import Buyer, Customer, Delivery, Receipt, SalesLedger, Transaction
    from app.services import ledger_farm  # noqa: F401  registers the guard: no ledger entry without its farm
    from app.models.supply import MilkDisposition, MilkLog # Inferred from finance API
    # The following modules are also imported for model discovery by Alembic.
    # The Cow model is imported from livestock.py as per the diagnosis.
    from app.models.livestock import Cow
    from app.models.audit import AuditLog
    from app.models.tenant import Tenant
    from app.models.farm import Farm
    from app.models.hr import Employee, Payroll, PayrollRun, PayrollRunLineItem
    # Correcting Genetics to GeneticProfile based on the relationship in the Cow model
    from app.models.genetics import GeneticProfile
    from app.models.messaging import ChatSession
    from app.models.idempotency import IdempotencyRecord
    from app.models.mfa import MfaSession, UserMfaCredential, UserMfaRecoveryCode
    from app.models.job_run import JobRun
    from app.models.subscription import SubscriptionLedgerEntry
    from app.models.notification import Notification

    from app.services.session_service import SessionService

    @jwt.token_in_blocklist_loader
    def is_token_revoked(_jwt_header, jwt_payload):
        token_id = jwt_payload.get('jti')
        if token_id and RevokedToken.query.filter_by(jti=token_id).first():
            return True
        # Password resets bump users.token_version, revoking every older token.
        return not SessionService.is_token_current(jwt_payload)

    from app.services.google_identity_provider import GoogleIdentityProvider
    GoogleIdentityProvider.init_app(app)

    from app.cli import register_cli
    register_cli(app)

    # --- Blueprint Registration ---
    from app.api.clinical import clinical_bp
    from app.api.auth import auth_bp
    from app.api.auth_google import auth_google_bp
    from app.api.auth_demo import auth_demo_bp
    from app.api.auth_mfa import auth_mfa_bp
    from app.api.subscription import subscription_bp
    from app.api.auth_recovery import auth_recovery_bp
    from app.api.auth_verification import auth_verification_bp
    from app.api.operations import operations_bp, operations_alias_bp
    from app.api.breeding import breeding_bp
    from app.api.calvings import calvings_bp
    from app.api.drying import drying_bp
    from app.api.notifications import notifications_bp
    from app.api.export import export_bp
    from app.api.inventory import inventory_bp
    from app.api.delivery_batches import delivery_batches_bp
    from app.api.finance import finance_bp
    from app.api.period_totals import period_totals_bp
    from app.api.farm_settings import farm_settings_bp
    from app.api.webhooks import webhooks_bp
    from app.api.whatsapp_webhook import whatsapp_bp
    from app.api.hr import hr_bp
    from app.api.tenant import tenant_bp
    from app.api.feed import feed_bp
    from app.api.nutrition import nutrition_bp
    from app.api.nutrition import nutrition_alias_bp
    from app.api.dashboard import dashboard_bp
    from app.api.herdsman import herdsman_bp
    from app.api.clinical import medical_alias_bp, safety_bp, veterinary_bp
    from app.api.herd import herd_bp
    from app.api.genetics import genetics_bp
    from app.api.reports import reports_bp
    from app.api.uploads import uploads_bp
    from app.api.milk_dispositions import milk_dispositions_bp
    from app.api.onboarding import onboarding_bp
    from app.api import api_bp

    # Register Global Error Handlers
    from app.utils.api_errors import register_error_handlers
    register_error_handlers(app)

    app.register_blueprint(auth_bp, url_prefix='/api/auth')
    app.register_blueprint(auth_verification_bp, url_prefix='/api/auth')
    app.register_blueprint(auth_recovery_bp, url_prefix='/api/auth')
    app.register_blueprint(auth_google_bp, url_prefix='/api/auth')
    app.register_blueprint(auth_demo_bp, url_prefix='/api/auth')
    app.register_blueprint(auth_mfa_bp, url_prefix='/api/auth')
    app.register_blueprint(subscription_bp, url_prefix='/api/subscription')
    app.register_blueprint(clinical_bp, url_prefix='/api/clinical')
    app.register_blueprint(operations_bp, url_prefix='/api/operations')
    app.register_blueprint(operations_alias_bp)
    app.register_blueprint(calvings_bp)
    app.register_blueprint(drying_bp)
    app.register_blueprint(breeding_bp, url_prefix='/api/v1/breeding')
    app.register_blueprint(notifications_bp, url_prefix='/api/v1/notifications')
    app.register_blueprint(export_bp)
    app.register_blueprint(inventory_bp)
    app.register_blueprint(finance_bp, url_prefix='/api/finance')
    app.register_blueprint(delivery_batches_bp)
    app.register_blueprint(finance_bp, url_prefix='/api', name='finance_legacy')
    app.register_blueprint(webhooks_bp)
    app.register_blueprint(whatsapp_bp)
    app.register_blueprint(hr_bp, url_prefix='/api/hr')
    app.register_blueprint(tenant_bp, url_prefix='/api/tenant')
    app.register_blueprint(feed_bp)
    app.register_blueprint(nutrition_bp)
    app.register_blueprint(nutrition_alias_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(herdsman_bp)
    app.register_blueprint(medical_alias_bp)
    app.register_blueprint(herd_bp, url_prefix='/api/herd')
    app.register_blueprint(safety_bp)
    app.register_blueprint(veterinary_bp)
    app.register_blueprint(genetics_bp, url_prefix='/api/v1/genetics')
    app.register_blueprint(reports_bp)
    app.register_blueprint(period_totals_bp)
    app.register_blueprint(farm_settings_bp)
    app.register_blueprint(uploads_bp)
    app.register_blueprint(milk_dispositions_bp)
    app.register_blueprint(onboarding_bp, url_prefix='/api/onboarding')
    app.register_blueprint(api_bp, url_prefix='/api')

    @app.route('/health', methods=['GET'])
    def health_check():
        return jsonify({
            "status": "Jivu Farm ERP Backend Online",
            "version": "1.0",
        }), 200

    return app
