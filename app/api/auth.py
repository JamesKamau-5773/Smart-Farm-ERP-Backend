from flask import Blueprint, request, jsonify
from flask_jwt_extended import get_jwt, jwt_required, get_jwt_identity
from app.services.auth_service import AuthService
from app.services.account_invitation_service import AccountInvitationService
from app.services.cooperative_service import CooperativeService
from app.services.password_reset_service import PasswordResetService
from app import limiter
from app.repositories.user_repo import UserRepository
from app.utils.jwt_payload import cooperative_name, normalize_tenant_type, parse_public_int_id, public_cooperative_id
from app.services.farm_context import farm_context
from app.services.page_access import normalize_page_access
from app.services.account_state_service import AccountStateService
from app.services.session_service import SessionService
from app.utils.rate_limiting import login_identifier_key
from app.utils.user_display import ROLE_LABELS, name_for_employee, name_for_user
from app.services.access_policy import capabilities_for
from app.utils.api_errors import ErrorCode, error_response

auth_bp = Blueprint('auth', __name__)


@auth_bp.route('/login', methods=['POST'])
@limiter.limit("10 per 10 minutes")
@limiter.limit("5 per minute")  # Redis throttle: Max 10 attempts per IP
@limiter.limit("10 per 15 minutes", key_func=login_identifier_key)
def login():
    # Some clients trigger preflight through wrapped decorators; keep login tolerant.
    if request.method == 'OPTIONS':
        return jsonify({"ok": True}), 200

    data = request.get_json(silent=True) or {}
    # `login` accepts a phone, email or username; the legacy fields still work.
    identifier = str(
        data.get('login') or data.get('email') or data.get('phone_number') or data.get('username') or ''
    ).strip()

    # Input Validation
    if not identifier or not data.get('password'):
        return error_response(ErrorCode.VALIDATION_ERROR, "login (phone, email or username) and password are required", status=400)

    return AuthService.authenticate_user(
        identifier,
        data['password'],
        farm_id=data.get('farm_id'),
    )


@auth_bp.route('/register', methods=['POST'])
@limiter.limit("5 per 10 minutes")
@limiter.limit("2 per minute")
def register():
    data = request.get_json(silent=True) or {}
    return AuthService.register_workspace(data, ip_address=request.remote_addr)


@auth_bp.route('/bootstrap-status', methods=['GET'])
def bootstrap_status():
    return jsonify({"bootstrap_available": AuthService.bootstrap_available()}), 200


@auth_bp.route('/switch-farm', methods=['POST'])
@jwt_required()
def switch_farm():
    data = request.get_json() or {}
    farm_id = data.get('farm_id')
    if not farm_id:
        return error_response(ErrorCode.VALIDATION_ERROR, "farm_id is required", status=400)

    user_id = get_jwt_identity()
    return AuthService.switch_farm(user_id, farm_id, auth_method=SessionService.auth_method_from_claims(get_jwt()))


@auth_bp.route('/logout', methods=['POST'])
def logout():
    return AuthService.logout_user()


@auth_bp.route('/claim-account', methods=['POST'])
def claim_account():
    data = request.get_json(silent=True) or {}
    token = (data.get('token') or '').strip()
    password = data.get('password') or ''
    username = data.get('username')
    if not token or not password:
        return error_response(ErrorCode.VALIDATION_ERROR, "token and password are required", status=400)
    return AccountInvitationService.claim_invite(token, password, username=username)


@auth_bp.route('/change-password', methods=['POST'])
@jwt_required()
def complete_password_reset():
    user_id = get_jwt_identity()
    user = UserRepository.get_by_id(int(user_id)) if user_id else None
    if not user:
        return error_response(ErrorCode.NOT_FOUND, 'User not found.', status=404)
    return PasswordResetService.complete_required_reset(
        user,
        request.get_json(silent=True) or {},
        get_jwt() or {},
        ip_address=request.remote_addr,
    )


@auth_bp.route('/password', methods=['POST'])
@jwt_required()
@limiter.limit("5 per 10 minutes")
def change_password():
    """Change your own password (or set one, for Google-only accounts) from the profile page.

    Body: {"current_password", "new_password", "confirm_password"}; current_password is not
    needed when account_flags.has_password is false. Signs out every other session and returns
    a fresh token for this one.
    """
    user_id = get_jwt_identity()
    user = UserRepository.get_by_id(int(user_id)) if user_id else None
    if not user:
        return error_response(ErrorCode.NOT_FOUND, 'User not found.', status=404)
    return PasswordResetService.change_password(
        user,
        request.get_json(silent=True) or {},
        get_jwt() or {},
        ip_address=request.remote_addr,
    )


@auth_bp.route('/me', methods=['GET'])
@jwt_required()
def me():
    user_id = get_jwt_identity()
    user = UserRepository.get_by_id(int(user_id)) if user_id else None
    if not user:
        return error_response(ErrorCode.NOT_FOUND, "User not found", status=404)

    from flask_jwt_extended import get_jwt
    claims = get_jwt() or {}
    tenant = getattr(user, 'tenant', None)

    phone_number = AuthService._resolve_phone_number(user)

    return jsonify({
        'id': user.id,
        'name': name_for_user(user),
        'username': user.username,
        'phone_number': phone_number,
        'email': user.email,
        'role': user.role,
        # For the profile page: how to show the role, since when, and the staff record if linked.
        'role_label': ROLE_LABELS.get(user.role, 'Team member'),
        'member_since': user.created_at.date().isoformat() if user.created_at else None,
        'staff_profile': _staff_profile(user),
        'is_active': user.is_active,
        'requires_password_reset': user.requires_password_reset,
        'farm_location': getattr(user, 'farm_location', None),
        'tenant_id': claims.get('tenant_id') or (f'tenant_{tenant.id}' if tenant else None),
        'tenant_name': claims.get('tenant_name') or (tenant.name if tenant else None),
        # Live from the tenant: cooperative_id / cooperative_name only for a cooperative.
        'tenant_type': normalize_tenant_type(tenant.tenant_type) if tenant else claims.get('tenant_type'),
        'cooperative_id': public_cooperative_id(tenant.id, tenant.tenant_type) if tenant else None,
        'cooperative_name': cooperative_name(tenant.name, tenant.tenant_type) if tenant else None,
        'farm_id': claims.get('farm_id'),
        'farm_name': claims.get('farm_name'),
        'available_farms': claims.get('available_farms', []),
        'permissions': [user.role],
        'page_access': normalize_page_access(user.page_access, user.role),
        # The protected actions this user may take (app/services/access_policy.py); the same rules
        # decide at the routes. docs/contracts/capabilities.md lists them.
        'capabilities': capabilities_for(user),
        **farm_context(_active_farm(user, claims)),
        'session_expires_at': _session_expires_at(claims),
        **AccountStateService.describe(user, SessionService.auth_method_from_claims(claims), jti=claims.get('jti')),
    }), 200


def _active_farm(user, claims):
    """The session's farm, if it is still one of the user's tenant's farms."""
    from app.models.farm import Farm

    try:
        farm_pk = parse_public_int_id(str(claims.get('farm_id')), 'farm_')
    except (TypeError, ValueError):
        return None
    return Farm.query.filter_by(id=farm_pk, tenant_id=user.tenant_id).first()


def _staff_profile(user):
    """The employee record linked to this login, or None. Only what the person may see of themselves."""
    employee = getattr(user, 'employee_profile', None)
    if not employee:
        return None
    return {
        'employee_id': employee.id,
        'full_name': name_for_employee(employee),
        'job_title': employee.role,
        'hire_date': employee.hire_date.isoformat() if employee.hire_date else None,
        'status': employee.status,
    }


def _session_expires_at(claims):
    from datetime import datetime, timezone

    exp = (claims or {}).get('exp')
    if not exp:
        return None
    return datetime.fromtimestamp(int(exp), tz=timezone.utc).isoformat().replace('+00:00', 'Z')


@auth_bp.route('/me', methods=['PATCH'])
@jwt_required()
def update_me():
    """Edit own profile. Supports updating name/farm_location and setting or
    clearing the WhatsApp phone number used by the bot.

    Body: {
        "name": str (optional),
        "farm_location": str (optional),
        "phone_number": str (optional; '' or null clears it),
        "email": str (optional; '' or null clears it)
    }
    """
    user_id = get_jwt_identity()
    user = UserRepository.get_by_id(int(user_id)) if user_id else None
    if not user:
        return error_response(ErrorCode.NOT_FOUND, "User not found", status=404)

    data = request.get_json(silent=True) or {}
    return AuthService.update_profile(user, data, ip_address=request.remote_addr)


@auth_bp.route('/status', methods=['GET'])
# @jwt_required() # We will implement role decorators in the next sprint
def status():
    """A simple endpoint to verify if the server is responding to auth routes."""
    return jsonify({"status": "Auth Blueprint is active."}), 200
