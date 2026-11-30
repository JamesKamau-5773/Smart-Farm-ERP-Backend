from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required, get_jwt, get_jwt_identity

from app.models.user import Role
from app.repositories.user_repo import UserRepository
from app import limiter
from app.services.admin_password_reset_service import AdminPasswordResetService
from app.services.cooperative_service import CooperativeService
from app.utils.current_user import require_current_user
from app.utils.rate_limiting import authenticated_user_key
from app.services.platform_access_service import PlatformAccessService
from app.utils.decorators import platform_admin_required
from app.utils.jwt_payload import cooperative_name, normalize_tenant_type, public_cooperative_id, public_tenant_id
from app.utils.api_errors import ErrorCode, error_response
from app.services.access_policy import MEMBERS_INVITE, member_roles_assignable_by, role_allows


tenant_bp = Blueprint('tenant', __name__)


def _member_manager():
    """The signed-in member administrator of their own tenant (never another tenant)."""
    user_id = get_jwt_identity()
    user = UserRepository.get_by_id(int(user_id)) if user_id else None
    if not user:
        return None, error_response(ErrorCode.NOT_FOUND, 'User not found.', status=404)

    if not role_allows(user, MEMBERS_INVITE):
        return None, error_response(ErrorCode.FORBIDDEN, 'Member administration access is required.', status=403)
    return user, None


def _assignable_roles_for(user):
    return set(member_roles_assignable_by(user))


@tenant_bp.route('/profile', methods=['GET'])
@jwt_required()
def profile():
    """Returns tenant metadata for the currently authenticated user."""
    user_id = get_jwt_identity()
    user = UserRepository.get_by_id(int(user_id)) if user_id else None
    if not user:
        return error_response(ErrorCode.NOT_FOUND, "User not found", status=404)

    tenant = getattr(user, 'tenant', None)
    claims = get_jwt() or {}

    if not tenant:
        # Fall back to JWT claims if DB tenant isn't available
        tenant_type = claims.get('tenant_type') or 'single'
        try:
            tenant_type = normalize_tenant_type(tenant_type)
        except ValueError:
            tenant_type = 'single'

        is_cooperative = tenant_type == 'cooperative'
        return jsonify({
            "tenant_id": claims.get('tenant_id'),
            "cooperative_id": claims.get('tenant_id') if is_cooperative else None,
            "tenant_name": claims.get('tenant_name'),
            "cooperative_name": claims.get('tenant_name') if is_cooperative else None,
            "tenant_type": tenant_type,
        }), 200

    return jsonify({
        "tenant_id": public_tenant_id(tenant.id),
        "cooperative_id": public_cooperative_id(tenant.id, tenant.tenant_type),
        "tenant_name": tenant.name,
        "cooperative_name": cooperative_name(tenant.name, tenant.tenant_type),
        "tenant_type": normalize_tenant_type(getattr(tenant, 'tenant_type', None)),
        "region": getattr(tenant, 'region', None),
        "registration_number": getattr(tenant, 'registration_number', None),
    }), 200


# Platform administration: the verified platform admin only. Cooperative admins manage their
# own tenant's members through /members/invite and /members/import below.
@tenant_bp.route('/cooperatives', methods=['POST'])
@jwt_required()
@platform_admin_required
def create_cooperative():
    data = request.get_json(silent=True) or {}
    return CooperativeService.create_cooperative(
        data, actor_id=require_current_user().id, ip_address=request.remote_addr,
    )


@tenant_bp.route('/cooperatives/<cooperative_id>/members', methods=['POST'])
@jwt_required()
@platform_admin_required
def invite_member(cooperative_id):
    tenant = PlatformAccessService.target_farm_tenant(cooperative_id)
    data = request.get_json(silent=True) or {}
    return CooperativeService.invite_member(tenant.id, data, Role.assignable_tenant_member_roles())


@tenant_bp.route('/cooperatives/<cooperative_id>/members/bulk', methods=['POST'])
@jwt_required()
@platform_admin_required
def import_members_csv(cooperative_id):
    tenant = PlatformAccessService.target_farm_tenant(cooperative_id)
    file_storage = request.files.get('file') or request.files.get('csv_file')
    return CooperativeService.import_members_from_csv(
        tenant.id, file_storage, Role.assignable_tenant_member_roles(),
        default_role=request.form.get('default_role'), actor_id=require_current_user().id,
    )


@tenant_bp.route('/members/invite', methods=['POST'])
@jwt_required()
def invite_current_tenant_member():
    user, error = _member_manager()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    return CooperativeService.invite_member(user.tenant_id, data, _assignable_roles_for(user))


@tenant_bp.route('/members/import', methods=['POST'])
@tenant_bp.route('/members/import-csv', methods=['POST'])
@jwt_required()
def import_current_tenant_members_csv():
    user, error = _member_manager()
    if error:
        return error
    file_storage = request.files.get('file') or request.files.get('csv_file')
    return CooperativeService.import_members_from_csv(
        user.tenant_id, file_storage, _assignable_roles_for(user),
        default_role=request.form.get('default_role'), actor_id=user.id,
    )


@tenant_bp.route('/users/<int:user_id>/password-reset', methods=['POST'])
@jwt_required()
@limiter.limit("10 per hour", key_func=authenticated_user_key)
def issue_member_password_reset(user_id):
    """Farm owner/admin creates a one-time reset link for a user in their tenant.
    Only the verified platform admin may do this for a user in another tenant."""
    actor = require_current_user()
    result = AdminPasswordResetService.issue(
        actor, user_id, ip_address=request.remote_addr,
        cross_tenant=PlatformAccessService.current_platform_admin() is not None,
    )
    return jsonify(result), 201
