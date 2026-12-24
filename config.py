import os
import tempfile
from datetime import timedelta
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from sqlalchemy.engine import make_url

load_dotenv()

_BACKEND_ROOT = os.path.dirname(os.path.abspath(__file__))


def _required_secret(env_name: str, fallback: str, min_length: int = 32) -> str:
    value = os.environ.get(env_name)
    production = os.environ.get('APP_ENV', 'development').lower() == 'production'
    if production and (not value or value == fallback or len(value) < min_length):
        raise RuntimeError(f'{env_name} must be set to a unique value of at least {min_length} characters in production.')
    return value or fallback


def _postgres_database_uri(env_name: str, fallback: str, *, required_in_production: bool = True) -> str:
    """Return a synchronous PostgreSQL URL using the installed psycopg v3 driver.

    Managed PostgreSQL providers, including Render, commonly provide URLs that
    begin with ``postgresql://``. SQLAlchemy maps that bare scheme to psycopg2,
    while this application installs psycopg (v3). Make the driver explicit so
    provider-supplied URLs work without requiring a second PostgreSQL driver.
    """
    value = os.environ.get(env_name)
    production = os.environ.get('APP_ENV', 'development').lower() == 'production'
    if production and required_in_production and not value:
        raise RuntimeError(f'{env_name} must be set in production.')
    value = value or fallback
    parsed = make_url(value)
    if not parsed.drivername.startswith('postgresql'):
        raise RuntimeError(f"{env_name} must use a PostgreSQL URI.")
    return parsed.set(drivername='postgresql+psycopg').render_as_string(hide_password=False)

def _optional_iso_date(env_name: str):
    """An ISO date (YYYY-MM-DD) from the environment, or None when unset. A malformed value
    refuses to start rather than being read as unset."""
    from datetime import date

    value = (os.environ.get(env_name) or '').strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise RuntimeError(f'{env_name} must be an ISO date (YYYY-MM-DD), got {value!r}.') from None


def assert_safe_runtime_environment(environ=None) -> None:
    """Refuse to run on Render unless APP_ENV is 'production'.

    Without it the app would quietly use development defaults: hard-coded fallback secrets,
    insecure cookies, no CSRF. Render sets RENDER in every service (web, cron, shell).
    """
    environ = os.environ if environ is None else environ
    app_env = (environ.get('APP_ENV') or 'development').strip().lower()
    if environ.get('RENDER') and app_env != 'production':
        raise RuntimeError(
            f"Refusing to start: this is a Render service (RENDER is set) but APP_ENV is {app_env!r}. "
            "Set APP_ENV=production in the service's environment."
        )


class Config:
    APP_ENV = os.environ.get('APP_ENV', 'development').lower()
    SECRET_KEY = _required_secret('SECRET_KEY', 'dev-secret-key-991-super-long')
    JWT_SECRET_KEY = _required_secret('JWT_SECRET_KEY', 'jwt-mgmt-7734-super-long-secret-key')

    # Security & JWT

    # Prefer explicit bearer auth when present. Cookie-only requests still use
    # the access-token cookie and retain Flask-JWT-Extended's CSRF validation.
    JWT_TOKEN_LOCATION = ['headers', 'cookies']
    JWT_COOKIE_SECURE = os.environ.get('JWT_COOKIE_SECURE', str(APP_ENV == 'production')) == 'True'
    JWT_COOKIE_HTTPONLY = True
    JWT_COOKIE_SAMESITE = os.environ.get('JWT_COOKIE_SAMESITE', 'Lax')
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(hours=2)
    JWT_COOKIE_CSRF_PROTECT = os.environ.get('JWT_COOKIE_CSRF_PROTECT', str(APP_ENV == 'production')) == 'True'
    JWT_CSRF_IN_COOKIES = True
    BOOTSTRAP_SUPER_ADMIN_KEY = os.environ.get('BOOTSTRAP_SUPER_ADMIN_KEY', '')
    # The HTTP bootstrap (POST /api/auth/register with role SUPER_ADMIN) is closed unless this is
    # True. Open it only to create the first super admin, then switch it off and remove the key.
    ALLOW_SUPER_ADMIN_BOOTSTRAP = os.environ.get('ALLOW_SUPER_ADMIN_BOOTSTRAP', 'False') == 'True'

    # Flask session cookie: only carries Authlib's OAuth state/nonce during the
    # Google redirect, which is a top-level navigation, so Lax is sufficient.
    SESSION_COOKIE_SECURE = JWT_COOKIE_SECURE
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'

    # Calendar dates for farm records (mixing, feeding) use the farm's local day.
    FARM_TIMEZONE = os.environ.get('FARM_TIMEZONE', 'Africa/Nairobi')
    # The farm day (Africa/Nairobi) subscriptions start. Unset: not started (no gate, no status).
    # Set it only once automatic payments are live (docs/production-checklist.md).
    SUBSCRIPTION_LAUNCH_DATE = _optional_iso_date('SUBSCRIPTION_LAUNCH_DATE')
    # Subscription payments by M-Pesa STK push (Daraja). Separate from the MPESA_* customer-payment
    # settings below. TILL_NUMBER set: Buy Goods (SHORTCODE is then the store number); unset: paybill.
    # Any required value missing: payments answer MPESA_NOT_CONFIGURED (503).
    SUBSCRIPTION_MPESA_ENVIRONMENT = os.environ.get('SUBSCRIPTION_MPESA_ENVIRONMENT', 'sandbox')
    SUBSCRIPTION_MPESA_CONSUMER_KEY = os.environ.get('SUBSCRIPTION_MPESA_CONSUMER_KEY')
    SUBSCRIPTION_MPESA_CONSUMER_SECRET = os.environ.get('SUBSCRIPTION_MPESA_CONSUMER_SECRET')
    SUBSCRIPTION_MPESA_SHORTCODE = os.environ.get('SUBSCRIPTION_MPESA_SHORTCODE')
    SUBSCRIPTION_MPESA_PASSKEY = os.environ.get('SUBSCRIPTION_MPESA_PASSKEY')
    SUBSCRIPTION_MPESA_TILL_NUMBER = os.environ.get('SUBSCRIPTION_MPESA_TILL_NUMBER') or None
    # The API's public origin (https://api.example.com); the callback path and token are appended.
    SUBSCRIPTION_MPESA_CALLBACK_BASE_URL = os.environ.get('SUBSCRIPTION_MPESA_CALLBACK_BASE_URL')
    # The secret path segment of the callback URL (long and random; rotate by changing it).
    SUBSCRIPTION_MPESA_CALLBACK_TOKEN = os.environ.get('SUBSCRIPTION_MPESA_CALLBACK_TOKEN')
    # Optional: comma-separated IPs allowed to call the callback (Safaricom's). Empty: off.
    SUBSCRIPTION_MPESA_CALLBACK_ALLOWED_IPS = tuple(
        ip.strip() for ip in os.environ.get('SUBSCRIPTION_MPESA_CALLBACK_ALLOWED_IPS', '').split(',') if ip.strip()
    )
    # Paying by M-Pesa outside the app (Send Money, Buy Goods or paybill) while in-app M-Pesa is paused:
    # the farm sends the money, then enters its M-Pesa code; the platform admin confirms it. One of
    # PAYBILL, TILL or PHONE is required (PAYBILL wins, then TILL); NAME is the name M-Pesa shows.
    SUBSCRIPTION_MANUAL_MPESA_PAYBILL = os.environ.get('SUBSCRIPTION_MANUAL_MPESA_PAYBILL') or None
    SUBSCRIPTION_MANUAL_MPESA_TILL = os.environ.get('SUBSCRIPTION_MANUAL_MPESA_TILL') or None
    SUBSCRIPTION_MANUAL_MPESA_PHONE = os.environ.get('SUBSCRIPTION_MANUAL_MPESA_PHONE') or None
    SUBSCRIPTION_MANUAL_MPESA_NAME = os.environ.get('SUBSCRIPTION_MANUAL_MPESA_NAME') or None

    # Authentication hardening
    FRONTEND_BASE_URL = os.environ.get('FRONTEND_BASE_URL', 'http://localhost:5173')
    # HMAC key for one-time codes and tokens; kept out of the database.
    AUTH_CODE_PEPPER = _required_secret('AUTH_CODE_PEPPER', 'dev-auth-code-pepper-not-for-production-use')
    AUTH_CHALLENGE_TTL_SECONDS = int(os.environ.get('AUTH_CHALLENGE_TTL_SECONDS', 600))
    AUTH_CHALLENGE_MAX_ATTEMPTS = int(os.environ.get('AUTH_CHALLENGE_MAX_ATTEMPTS', 5))

    # Platform admin (SUPER_ADMIN) sessions and two-factor authentication (TOTP).
    # Fernet keys (comma-separated, newest first) that encrypt TOTP secrets at rest. Generate one with
    # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())".
    # Without a key the 2FA endpoints answer 503 and the super admin cannot finish signing in.
    MFA_ENCRYPTION_KEYS = os.environ.get('MFA_ENCRYPTION_KEYS', '')
    MFA_ISSUER = os.environ.get('MFA_ISSUER', 'Maziwa Smart')
    # Before 2FA the super admin's token lasts this long and can only complete 2FA or log out.
    PLATFORM_ADMIN_PENDING_MFA_MINUTES = int(os.environ.get('PLATFORM_ADMIN_PENDING_MFA_MINUTES', 10))
    # After 2FA. There are no refresh tokens: the super admin signs in again when it ends.
    PLATFORM_ADMIN_SESSION_MINUTES = int(os.environ.get('PLATFORM_ADMIN_SESSION_MINUTES', 30))

    # Google sign-in (OAuth 2.0 / OpenID Connect via Authlib)
    GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID')
    GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET')
    # Must exactly match an authorised redirect URI in Google Cloud Console.
    GOOGLE_REDIRECT_URI = os.environ.get('GOOGLE_REDIRECT_URI')

    # Transactional email (Resend)
    RESEND_API_KEY = os.environ.get('RESEND_API_KEY')
    # Logging (app/utils/logging_setup.py) and optional error monitoring (app/utils/monitoring.py).
    LOG_LEVEL = os.environ.get('LOG_LEVEL', 'INFO')
    # Sentry is on only when this is set; events are scrubbed of personal data.
    SENTRY_DSN = os.environ.get('SENTRY_DSN') or None
    EMAIL_FROM = os.environ.get('EMAIL_FROM')
    # 'sync' (default): send during the request. 'celery': queue for a worker; set it only where a
    # Celery worker is deployed. (Replaces AUTH_EMAIL_ASYNC, which defaulted to queueing in
    # production although no worker runs there.)
    EMAIL_DELIVERY = (os.environ.get('EMAIL_DELIVERY') or 'sync').strip().lower()
    # Scheduled jobs (app/jobs): how long idempotency records are kept before the daily purge.
    IDEMPOTENCY_RETENTION_DAYS = int(os.environ.get('IDEMPOTENCY_RETENTION_DAYS') or 30)

    # CORS: Whitelist of allowed origins for better security
    _DEFAULT_CORS_ORIGINS = ','.join((
        'http://localhost:5173',
        'http://localhost:5175',
        'http://localhost:4173',
        'http://127.0.0.1:5173',
        'http://127.0.0.1:5175',
        'http://127.0.0.1:4173',
    ))
    CORS_ALLOWED_ORIGINS = tuple(
        origin.strip()
        for origin in os.environ.get('CORS_ALLOWED_ORIGINS', _DEFAULT_CORS_ORIGINS).split(',')
        if origin.strip()
    )

    # Headers holding the visitor's IP, set by a proxy we trust (app/utils/client_ip.py).
    # Production runs on Render behind Cloudflare, which overwrites both headers; set
    # CLIENT_IP_HEADERS= (empty) for a production server reachable without that proxy.
    CLIENT_IP_HEADERS = tuple(
        header.strip()
        for header in os.environ.get(
            'CLIENT_IP_HEADERS',
            'True-Client-IP,CF-Connecting-IP' if APP_ENV == 'production' else '',
        ).split(',')
        if header.strip()
    )

    SQLALCHEMY_DATABASE_URI = _postgres_database_uri(
        'DATABASE_URL',
        'postgresql+psycopg://postgres:password@localhost:5433/jivu_farm_db',
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Database errors must not carry the bound values (phones, emails, names, hashes) into logs.
    # Neon suspends the database after ~5 idle minutes and closes its connections; a pooled
    # connection it closed fails the first request after a quiet spell (demo start, login).
    # pool_pre_ping checks a connection before handing it out and replaces a dead one;
    # pool_recycle replaces any connection older than the given seconds, below Neon's 5 minutes.
    DATABASE_POOL_PRE_PING = (os.environ.get('DATABASE_POOL_PRE_PING') or 'true').strip().lower() != 'false'
    DATABASE_POOL_RECYCLE_SECONDS = int(os.environ.get('DATABASE_POOL_RECYCLE_SECONDS') or 240)
    SQLALCHEMY_ENGINE_OPTIONS = {
        'hide_parameters': True,
        'pool_pre_ping': DATABASE_POOL_PRE_PING,
        'pool_recycle': DATABASE_POOL_RECYCLE_SECONDS,
    }
    MAX_CONTENT_LENGTH = int(os.environ.get('MAX_CONTENT_LENGTH', 5 * 1024 * 1024))

    # Uploaded file storage (certificates, animal photos, etc.)
    UPLOAD_ROOT = os.environ.get('UPLOAD_ROOT', os.path.join(_BACKEND_ROOT, 'instance', 'uploads'))
    # Where uploads are kept (app/services/media_storage.py): 'cloudinary' when CLOUDINARY_URL
    # (cloudinary://API_KEY:API_SECRET@CLOUD_NAME) is set, as on Render, whose own disk is wiped on
    # every deploy; 'local' (UPLOAD_ROOT) otherwise. MEDIA_STORAGE overrides the choice.
    CLOUDINARY_URL = os.environ.get('CLOUDINARY_URL') or None
    MEDIA_STORAGE = (os.environ.get('MEDIA_STORAGE') or ('cloudinary' if CLOUDINARY_URL else 'local')).strip().lower()
    # Top-level Cloudinary folder, so this app's files stay apart from anything else in the account.
    CLOUDINARY_FOLDER = os.environ.get('CLOUDINARY_FOLDER', 'maziwa')

    # Public demo account ("Try the live demo"). Off unless explicitly enabled;
    # when off, POST /api/auth/demo returns 404.
    DEMO_ENABLED = os.environ.get('DEMO_ENABLED', 'False') == 'True'
    # Demo sessions are short and cannot be refreshed (there are no refresh tokens).
    DEMO_SESSION_MINUTES = int(os.environ.get('DEMO_SESSION_MINUTES', 45))
    # Per-IP limits on starting a demo session (flask-limiter syntax, ';' separated).
    DEMO_LOGIN_RATE_LIMIT = os.environ.get('DEMO_LOGIN_RATE_LIMIT', '5 per minute;20 per hour')

    # Rate Limiting
    RATELIMIT_STORAGE_URI = os.environ.get('REDIS_URL','redis://localhost:6379/0')
    RATELIMIT_HEADERS_ENABLED = True

    # Celery
    CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://localhost:6379/1')
    CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'redis://localhost:6379/2')

    # --- ERP SPECIFIC ---
    # Ensure all numbers are handled with precision (MoE Compliance)
    JSON_SORT_KEYS = False



    # M-Pesa Configuration
    MPESA_ENVIRONMENT = os.environ.get('MPESA_ENVIRONMENT', 'sandbox')
    MPESA_CONSUMER_KEY = os.environ.get('MPESA_CONSUMER_KEY')
    MPESA_CONSUMER_SECRET = os.environ.get('MPESA_CONSUMER_SECRET')
    MPESA_BUSINESS_SHORTCODE = os.environ.get('MPESA_BUSINESS_SHORTCODE')
    MPESA_PASSKEY = os.environ.get('MPESA_PASSKEY')
    MPESA_CALLBACK_URL = os.environ.get('MPESA_CALLBACK_URL')

    # WhatsApp Cloud API Configuration (Meta)
    WHATSAPP_APP_SECRET = os.environ.get('WHATSAPP_APP_SECRET')
    WHATSAPP_VERIFY_TOKEN = os.environ.get('WHATSAPP_VERIFY_TOKEN')
    WHATSAPP_ACCESS_TOKEN = os.environ.get('WHATSAPP_ACCESS_TOKEN')
    WHATSAPP_PHONE_NUMBER_ID = os.environ.get('WHATSAPP_PHONE_NUMBER_ID')
    # Public E.164 number users send reverse-OTP codes to (e.g. +254700000000).
    WHATSAPP_BUSINESS_NUMBER = os.environ.get('WHATSAPP_BUSINESS_NUMBER')
    # Development only: log outbound WhatsApp messages instead of sending them.
    WHATSAPP_DRY_RUN = APP_ENV != 'production' and os.environ.get('WHATSAPP_DRY_RUN', 'False') == 'True'


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = 'test-secret-key-that-is-at-least-thirty-two-characters'
    JWT_SECRET_KEY = 'test-jwt-secret-key-that-is-at-least-thirty-two-characters'
    # This class body runs on every import of config, production included, where no
    # test database exists; only the tests themselves need it.
    SQLALCHEMY_DATABASE_URI = _postgres_database_uri(
        'TEST_DATABASE_URL',
        'postgresql+psycopg://postgres:password@localhost:5433/jivu_farm_db_test',
        required_in_production=False,
    )
    RATELIMIT_STORAGE_URI = 'memory://'
    # bcrypt's minimum cost: hashing at the production cost (12) took ~0.3 s per password.
    BCRYPT_LOG_ROUNDS = 4
    # The test database is thrown away: commits need not wait for the disk flush.
    # The session runs in UTC, as production's (Neon) does, so a farm day taken from the
    # session's clock instead of app/utils/clock.py fails here (tests/test_clock.py checks it).
    # These connect_args are tests only (see docs/production-checklist.md); the base options stay.
    SQLALCHEMY_ENGINE_OPTIONS = {
        **Config.SQLALCHEMY_ENGINE_OPTIONS,
        'connect_args': {'options': '-c synchronous_commit=off -c timezone=UTC'},
    }
    # Tests set REMOTE_ADDR directly; tests/test_client_ip.py enables the headers itself.
    CLIENT_IP_HEADERS = ()
    WTF_CSRF_ENABLED = False
    JWT_COOKIE_CSRF_PROTECT = False
    AUTH_CODE_PEPPER = 'test-auth-code-pepper-that-is-at-least-thirty-two-characters'
    # Subscriptions are off in tests whatever the environment holds; subscription tests set it.
    SUBSCRIPTION_LAUNCH_DATE = None
    # Subscription M-Pesa is off in tests; payment tests set it and mock every Daraja call.
    SUBSCRIPTION_MPESA_CONSUMER_KEY = None
    SUBSCRIPTION_MPESA_CONSUMER_SECRET = None
    SUBSCRIPTION_MPESA_SHORTCODE = None
    SUBSCRIPTION_MPESA_PASSKEY = None
    SUBSCRIPTION_MPESA_TILL_NUMBER = None
    SUBSCRIPTION_MPESA_CALLBACK_BASE_URL = None
    SUBSCRIPTION_MPESA_CALLBACK_TOKEN = None
    SUBSCRIPTION_MPESA_CALLBACK_ALLOWED_IPS = ()
    SUBSCRIPTION_MANUAL_MPESA_PAYBILL = None
    SUBSCRIPTION_MANUAL_MPESA_TILL = None
    SUBSCRIPTION_MANUAL_MPESA_PHONE = None
    SUBSCRIPTION_MANUAL_MPESA_NAME = None
    # External services are off in tests whatever the developer's .env holds; a test that needs
    # one sets or mocks it explicitly.
    GOOGLE_CLIENT_ID = None
    GOOGLE_CLIENT_SECRET = None
    GOOGLE_REDIRECT_URI = None
    RESEND_API_KEY = None
    SENTRY_DSN = None
    # Test-only key for TOTP secrets, generated per test process (never committed).
    MFA_ENCRYPTION_KEYS = Fernet.generate_key().decode('ascii')
    EMAIL_DELIVERY = 'sync'
    FRONTEND_BASE_URL = 'https://app.example.test'
    # Isolated from the real instance/uploads tree so test runs never write/delete real files.
    UPLOAD_ROOT = os.environ.get('TEST_UPLOAD_ROOT', tempfile.mkdtemp(prefix='jivu_test_uploads_'))
    # Tests never reach Cloudinary; the Cloudinary path is tested with the SDK mocked.
    CLOUDINARY_URL = None
    MEDIA_STORAGE = 'local'
