import logging

from flask import g, request
from flask_jwt_extended import get_jwt, get_jwt_identity, verify_jwt_in_request
from sqlalchemy import text
from app import db
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import current_tenant_id

log = logging.getLogger(__name__)


def enforce_page_access():
    from app.services.page_access import enforce_page_access as enforce
    return enforce()


def _looks_like_bearer_jwt(value):
    if not value:
        return False

    raw_value = str(value).strip()
    if not raw_value.lower().startswith('bearer '):
        return False

    token = raw_value[7:].strip()
    if not token or token.lower() in {'null', 'undefined', 'none'}:
        return False

    parts = token.split('.')
    return len(parts) == 3 and all(parts)


def _drop_invalid_authorization_header():
    try:
        from flask import request
    except Exception:
        return

    authorization_header = request.headers.get('Authorization')
    if authorization_header and not _looks_like_bearer_jwt(authorization_header):
        request.environ.pop('HTTP_AUTHORIZATION', None)

def set_tenant_context():
    """
    Sets the 'app.current_tenant_id' for the current database session and g.tenant_id.

    This function is executed before each request. It retrieves the tenant_id
    from the JWT claims of the authenticated user and sets it as a
    runtime parameter for the current PostgreSQL session. This is essential
    for enforcing Row-Level Security (RLS) policies, ensuring that users
    can only access data belonging to their tenant.

    If no user is authenticated (i.e., for public routes), this setting
    is not applied, and access is determined by the default RLS behavior.
    """
    g.actor_id = None
    g.auth_method = None
    g.tenant_id = None
    g.farm_id = None

    _drop_invalid_authorization_header()

    try:
        verify_jwt_in_request(optional=True)
    except Exception:
        return

    try:
        identity = get_jwt_identity()
    except RuntimeError:
        return
    if not identity:
        return

    try:
        claims = get_jwt() or {}
    except RuntimeError:
        return
    tenant_id = claims.get("tenant_id")
    farm_id = claims.get("farm_id")

    g.actor_id = identity
    g.auth_method = claims.get("amr")
    g.tenant_id = tenant_id
    g.farm_id = farm_id

    if tenant_id:
        try:
            tenant_pk = current_tenant_id()
            if tenant_pk is not None:
                # Set the tenant_id for the current transaction (used by RLS)
                # Only supported/needed on PostgreSQL.
                if db.engine.dialect.name == 'postgresql':
                    db.session.execute(
                        text("SELECT set_config('app.current_tenant_id', :tenant_id, true)"),
                        {"tenant_id": str(tenant_pk)},
                    )
        except Exception:
            log.exception('could not set the tenant context', extra={'event': 'tenant_context_failed'})


def enforce_demo_read_only():
    """The single enforcement point for demo sessions (see app.services.demo_access_policy).

    Runs right after the tenant context is set, before any other gate or
    endpoint, so a refused request has no side effects at all.
    """
    actor_id = getattr(g, 'actor_id', None)
    if actor_id is None:
        return None

    from app.services.demo_account import DemoAccount
    from app.services.demo_access_policy import denial_for

    if not DemoAccount.is_demo_actor(actor_id):
        return None

    denial = denial_for(
        method=request.method,
        endpoint=request.endpoint,
        path=request.path,
        google_intent=_google_oauth_intent(),
        export_format=request.args.get('format'),
    )
    if denial is None:
        return None
    return error_response(denial.code, denial.message, status=denial.status, extra=denial.extra)


def enforce_platform_session():
    """The single enforcement point for SUPER_ADMIN sessions (see app.services.platform_session_policy).

    Until 2FA passes for this session it may only finish 2FA, read /me or log out;
    afterwards only auth and platform endpoints. The role is read live from the database.
    """
    actor_id = getattr(g, 'actor_id', None)
    if actor_id is None:
        return None

    from app.models.user import Role, User
    from app.services.mfa_service import MfaService
    from app.services.platform_session_policy import denial_for

    try:
        user = db.session.get(User, int(actor_id))
    except (TypeError, ValueError):
        return None
    if user is None or user.role != Role.SUPER_ADMIN:
        return None

    claims = get_jwt() or {}
    denial = denial_for(
        endpoint=request.endpoint,
        path=request.path,
        method=request.method,
        mfa_verified=MfaService.session_verified(user, claims.get('jti')),
    )
    if denial is None:
        return None
    return error_response(denial.code, denial.message, status=denial.status, extra=denial.extra)


def _google_oauth_intent():
    if not (request.endpoint or '').startswith('auth_google.'):
        return None
    from flask import session
    from app.api.auth_google import OAUTH_CONTEXT_KEY

    pending = session.get(OAUTH_CONTEXT_KEY) or {}
    return request.args.get('intent') or pending.get('intent')


def enforce_subscription_read_only():
    """The single enforcement point for READ_ONLY farms (see app.services.subscription_access_policy).

    Runs after the other gates and before idempotency handling, so a refused write leaves no
    trace and its Idempotency-Key can be used again once the farm has renewed.
    """
    actor_id = getattr(g, 'actor_id', None)
    if actor_id is None:
        return None

    from app.services.subscription_access_policy import is_gated, write_refused

    if not is_gated(request.method, request.endpoint):
        return None

    from app.models.tenant import Tenant
    from app.services import subscription_service
    from app.services.subscription_status import Status

    tenant_id = current_tenant_id()
    tenant = db.session.get(Tenant, tenant_id) if tenant_id is not None else None
    state = subscription_service.state_for(tenant)
    if state is None or not write_refused(request.method, request.endpoint, state.status):
        return None
    if state.status == Status.NOT_STARTED:
        return error_response(
            ErrorCode.SUBSCRIPTION_NOT_STARTED,
            "This farm's trial starts when the owner verifies their phone number; until then records cannot be changed.",
            status=403,
            details={'status': state.status},
        )
    return error_response(
        ErrorCode.SUBSCRIPTION_READ_ONLY,
        'The subscription has ended: this farm can view and export its records but not change them.',
        status=402,
        details={'status': state.status, 'read_only_since': subscription_service.read_only_since(state)},
    )


def begin_idempotent_request():
    g.idempotency_record = None
    if request.method not in {'POST', 'PUT', 'PATCH', 'DELETE'} or not request.is_json:
        return None

    key = request.headers.get('Idempotency-Key')
    tenant_id = current_tenant_id()
    actor_id = getattr(g, 'actor_id', None)
    if not key or tenant_id is None or actor_id is None:
        return None

    from app.services.idempotency_service import (
        IdempotencyConflictError,
        IdempotencyInProgressError,
        IdempotencyService,
    )

    try:
        record, replay = IdempotencyService.begin(
            tenant_id=tenant_id,
            actor_id=actor_id,
            key=key,
            method=request.method,
            path=request.full_path.rstrip('?'),
            body=request.get_data(cache=True),
        )
    except IdempotencyConflictError as error:  # A ValueError too, so it must come first.
        return error_response(ErrorCode.IDEMPOTENCY_KEY_REUSED, str(error), status=422, extra={'message': str(error)})
    except ValueError as error:
        return error_response(ErrorCode.INVALID_IDEMPOTENCY_KEY, str(error), status=422, extra={'message': str(error)})
    except IdempotencyInProgressError as error:
        return error_response(ErrorCode.IDEMPOTENCY_IN_PROGRESS, str(error), status=409, extra={'message': str(error)})

    if replay is not None:
        return replay
    g.idempotency_record = record
    return None


def enforce_required_password_reset():
    actor_id = getattr(g, 'actor_id', None)
    if actor_id is None:
        return None

    allowed_endpoints = {
        'auth.login',
        'auth.register',
        'auth.bootstrap_status',
        'auth.claim_account',
        'auth.me',
        'auth.complete_password_reset',
        'auth.logout',
        'auth.status',
    }
    if request.endpoint in allowed_endpoints or (request.endpoint or '').startswith('auth_recovery.'):
        return None

    from app.models.user import User

    try:
        user = db.session.get(User, int(actor_id))
    except (TypeError, ValueError):
        user = None
    if user and user.requires_password_reset:
        return error_response(ErrorCode.PASSWORD_RESET_REQUIRED, 'Password configuration is required before accessing this resource.', status=403)
    return None


PHONE_VERIFICATION_ALLOWED_ENDPOINTS = {
    'auth.me',
    'auth.update_me',
    'auth.logout',
    'auth.status',
    'auth_verification.start_phone_verification',
    'auth_verification.phone_verification_status',
}


def enforce_phone_verification():
    """Sessions started through Google stay restricted until the account has a
    verified phone. Checked against live state so verification takes effect
    without a new login."""
    actor_id = getattr(g, 'actor_id', None)
    if actor_id is None or request.method == 'OPTIONS':
        return None
    if request.endpoint in PHONE_VERIFICATION_ALLOWED_ENDPOINTS:
        return None
    if (request.endpoint or '').startswith(('auth_recovery.', 'auth_google.')):
        return None

    from app.models.user import User
    from app.services.account_state_service import AccountStateService

    try:
        user = db.session.get(User, int(actor_id))
    except (TypeError, ValueError):
        user = None
    if user and AccountStateService.requires_phone_verification(user, getattr(g, 'auth_method', None)):
        return error_response(ErrorCode.PHONE_VERIFICATION_REQUIRED, 'Verify your phone number before accessing this resource.', status=403)
    return None


def finish_request(response):
    """The end of every request's transaction: an answer of 400 or above saves nothing.

    What a service keeps on purpose when it refuses (a failed sign-in step on the audit trail, a
    payment M-Pesa refused) it commits itself, before refusing. Everything else is rolled back here,
    before the answer is stored for its Idempotency-Key: storing it commits the session.
    """
    from app.services.idempotency_service import IdempotencyService

    record = g.pop('idempotency_record', None)
    stores_answer = record is not None and IdempotencyService.is_held(record)  # Asked before the rollback.
    if response.status_code >= 400:
        db.session.rollback()
    if stores_answer:
        IdempotencyService.complete(record, response)
    if record is not None:
        response.headers['Idempotency-Replayed'] = 'false'
    return response

