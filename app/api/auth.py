from flask import Blueprint, request, jsonify
from flask_jwt_extended import get_jwt, jwt_required, get_jwt_identity
from app.services.auth_service import AuthService
from app.services.account_invitation_service import AccountInvitationService
from app.services.cooperative_service import CooperativeService
from app.services.password_reset_service import PasswordResetService
from app import limiter
from app.repositories.user_repo import UserRepository
from app.utils.jwt_payload import parse_public_int_id
from app.services.session_service import SessionService
from app.utils.rate_limiting import login_identifier_key
from app.services.session_payload import session_farms, session_fields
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
    farms = session_farms(tenant)
    return jsonify(session_fields(
        user, tenant=tenant, active_farm=_active_farm(farms, claims), farms=farms,
        auth_method=SessionService.auth_method_from_claims(claims), jti=claims.get('jti'),
        expires_at=_expires_at(claims),
    )), 200


def _active_farm(farms, claims):
    """The session's farm, if it is still one of the tenant's farms."""
    try:
        farm_pk = parse_public_int_id(str(claims.get('farm_id')), 'farm_')
    except (TypeError, ValueError):
        return None
    return next((farm for farm in farms if farm.id == farm_pk), None)


def _expires_at(claims):
    from datetime import datetime, timezone

    exp = (claims or {}).get('exp')
    return datetime.fromtimestamp(int(exp), tz=timezone.utc) if exp else None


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
