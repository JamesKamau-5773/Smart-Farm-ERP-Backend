from flask import Blueprint, request
from flask_jwt_extended import get_jwt, jwt_required

from app.services.account_invitation_service import AccountInvitationService
from app.services.account_provisioning_service import AccountProvisioningService
from app.services.access_policy import STAFF_ONBOARD, staff_roles_assignable_by
from app.utils.current_user import require_current_user
from app.utils.decorators import requires
from app.utils.jwt_payload import parse_public_int_id
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import require_tenant_id


onboarding_bp = Blueprint('onboarding', __name__)


def _request_context(data):
    tenant_id = require_tenant_id()
    claims = get_jwt() or {}
    try:
        actor_id = int(claims.get('sub'))
        employee_id = parse_public_int_id(data.get('employee_id') or data.get('employeeId'), 'staff_')
    except (TypeError, ValueError):
        return None
    return tenant_id, actor_id, employee_id


@onboarding_bp.route('/invite', methods=['POST'])
@jwt_required()
@requires(STAFF_ONBOARD)
def invite_employee():
    data = request.get_json(silent=True) or {}
    context = _request_context(data)
    if context is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Valid tenant, actor, and employee_id are required.', status=400)
    tenant_id, actor_id, employee_id = context
    return AccountInvitationService.invite_employee(
        tenant_id,
        employee_id,
        data,
        actor_id=actor_id,
        assignable_roles=staff_roles_assignable_by(require_current_user()),
        ip_address=request.remote_addr,
    )


@onboarding_bp.route('/provision', methods=['POST'])
@jwt_required()
@requires(STAFF_ONBOARD)
def provision_employee():
    data = request.get_json(silent=True) or {}
    context = _request_context(data)
    if context is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Valid tenant, actor, and employee_id are required.', status=400)
    tenant_id, actor_id, employee_id = context
    return AccountProvisioningService.provision_employee(
        tenant_id,
        employee_id,
        data,
        actor_id=actor_id,
        assignable_roles=staff_roles_assignable_by(require_current_user()),
        ip_address=request.remote_addr,
    )
