from flask import Blueprint, request, jsonify, send_file
from flask_jwt_extended import jwt_required, get_jwt
from io import BytesIO

from app.models.user import Role
from app.services.access_policy import staff_roles_assignable_by
from app.services.account_invitation_service import AccountInvitationService
from app.services.calving_undo_access import FIELD as UNDO_ACCESS_FIELD, CalvingUndoAccess
from app.services.employee_advance_service import EmployeeAdvanceService
from app.services.employee_offboarding_service import EmployeeOffboardingService
from app.services.hr_serializers import EmployeeSerializer, LoanMovementSerializer
from app.services.hr_service import HRService
from app.services.payroll_run_service import PayrollRunService
from app.services.staffing_recommendation_service import StaffingRecommendationService
from app.services.page_access import normalize_page_access
from app.repositories.hr_repo import EmployeeRepository
from app.services.payroll_summary_service import PayrollSummaryService
from app.services.payslip_service import PayslipService
from app.utils.api_errors import ApiError
from app.utils.decorators import role_required
from app.utils.jwt_payload import parse_public_int_id
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import require_tenant_id
from app.utils.current_user import require_current_user

hr_bp = Blueprint('hr', __name__)


def _get_farm_id_from_claims():
    farm_public_id = (get_jwt() or {}).get('farm_id')
    if not farm_public_id:
        return None
    try:
        return parse_public_int_id(farm_public_id, 'farm_')
    except (TypeError, ValueError):
        return None


def _actor_id():
    try:
        return int(get_jwt().get('sub'))
    except (TypeError, ValueError):
        return None


def _tenant_and_staff(staff_id):
    tenant_id = require_tenant_id()
    staff_pk = _parse_staff_id(staff_id)
    if staff_pk is None:
        raise ApiError('VALIDATION_ERROR', 'Valid tenant and staff id are required.')
    return tenant_id, staff_pk


def _parse_staff_id(staff_id):
    try:
        return parse_public_int_id(staff_id, 'staff_')
    except (TypeError, ValueError):
        return None


@hr_bp.route('/staff', methods=['POST'])
@hr_bp.route('/employees', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def register_staff():
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    return jsonify(HRService.register_employee(tenant_id, data)), 201


@hr_bp.route('/staff/<staff_id>/account-invite', methods=['POST'])
@hr_bp.route('/employees/<staff_id>/account-invite', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def invite_staff_account(staff_id):
    tenant_id = require_tenant_id()

    staff_pk = _parse_staff_id(staff_id)
    if staff_pk is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Missing or invalid staff id.', status=400)

    return AccountInvitationService.invite_employee(
        tenant_id, staff_pk, request.get_json(silent=True) or {},
        assignable_roles=staff_roles_assignable_by(require_current_user()),
    )


@hr_bp.route('/staff/<staff_id>/page-access', methods=['PATCH'])
@hr_bp.route('/employees/<staff_id>/page-access', methods=['PATCH'])
@jwt_required()
@role_required(Role.FARMER)
def update_staff_page_access(staff_id):
    if str((get_jwt() or {}).get('role') or '').upper() != Role.FARMER:
        return error_response(ErrorCode.FORBIDDEN, 'Only the farm owner can change staff page access.', status=403)

    tenant_id = require_tenant_id()
    staff_pk = _parse_staff_id(staff_id)
    if staff_pk is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Valid tenant and staff id are required.', status=400)

    employee = EmployeeRepository.get_by_id_for_tenant(staff_pk, tenant_id)
    if not employee or not employee.user:
        return error_response(ErrorCode.NOT_FOUND, 'Linked staff account not found.', status=404)

    data = request.get_json(silent=True) or {}
    changes_pages, changes_undo = 'page_access' in data, UNDO_ACCESS_FIELD in data
    if not changes_pages and not changes_undo:
        return error_response(ErrorCode.VALIDATION_ERROR, 'page_access is required.', status=400)
    # Everything is checked before anything changes, so a refusal leaves both as they were.
    user, actor = employee.user, require_current_user()
    can_undo = CalvingUndoAccess.check(user, data[UNDO_ACCESS_FIELD], actor) if changes_undo else None
    try:
        pages = normalize_page_access(data['page_access'], user.role) if changes_pages else None
    except ValueError as error:
        return error_response(ErrorCode.VALIDATION_ERROR, str(error), status=400)
    if changes_pages:
        user.page_access = pages
    if changes_undo:
        CalvingUndoAccess.save(user, can_undo)

    from app import db
    db.session.commit()
    return jsonify({
        'employee_id': employee.id,
        'user_id': employee.user_id,
        'page_access': user.page_access,
        **CalvingUndoAccess.describe(user, actor),
    }), 200


@hr_bp.route('/staff/<staff_id>', methods=['GET'])
@hr_bp.route('/employees/<staff_id>', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def get_staff(staff_id):
    tenant_id = require_tenant_id()

    staff_pk = _parse_staff_id(staff_id)
    if staff_pk is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Missing or invalid staff id.', status=400)

    return jsonify(HRService.get_employee(tenant_id, staff_pk)), 200


@hr_bp.route('/staff/<staff_id>', methods=['PATCH'])
@hr_bp.route('/employees/<staff_id>', methods=['PATCH'])
@jwt_required()
@role_required(Role.FARMER)
def update_staff(staff_id):
    tenant_id = require_tenant_id()

    staff_pk = _parse_staff_id(staff_id)
    if staff_pk is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Missing or invalid staff id.', status=400)

    data = request.get_json() or {}
    actor_id = get_jwt().get('sub')
    try:
        actor_id = int(actor_id) if actor_id is not None else None
    except (TypeError, ValueError):
        actor_id = None
    return jsonify(HRService.update_employee(tenant_id, staff_pk, data, actor_id=actor_id)), 200


@hr_bp.route('/staff/<staff_id>/verify-return', methods=['POST'])
@hr_bp.route('/employees/<staff_id>/verify-return', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def verify_staff_return(staff_id):
    tenant_id = require_tenant_id()

    staff_pk = _parse_staff_id(staff_id)
    if staff_pk is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Missing or invalid staff id.', status=400)

    data = request.get_json() or {}
    actor_id = get_jwt().get('sub')
    try:
        actor_id = int(actor_id) if actor_id is not None else None
    except (TypeError, ValueError):
        actor_id = None
    return jsonify(HRService.verify_return(tenant_id, staff_pk, data, actor_id=actor_id)), 200


@hr_bp.route('/staff', methods=['GET'])
@hr_bp.route('/employees', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def list_staff():
    tenant_id = require_tenant_id()

    return jsonify(HRService.list_employees(tenant_id)), 200


@hr_bp.route('/staffing-recommendations', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def staffing_recommendations():
    tenant_id = require_tenant_id()

    employee_count = EmployeeRepository.count_active_by_tenant(tenant_id)
    return jsonify(StaffingRecommendationService.recommend(employee_count)), 200


@hr_bp.route('/payroll', methods=['POST'])
@hr_bp.route('/payroll-records', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def create_payroll():
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    return jsonify(HRService.create_payroll(tenant_id, data)), 201


@hr_bp.route('/payroll/runs', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def create_payroll_run():
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    claims = get_jwt()
    generated_by = claims.get('sub')
    farm_id = _get_farm_id_from_claims()
    return jsonify(PayrollRunService.create(tenant_id, data, generated_by=generated_by, farm_id=farm_id)), 200


@hr_bp.route('/payroll/runs', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def list_payroll_runs():
    tenant_id = require_tenant_id()
    return jsonify(PayrollRunService.list_runs(tenant_id)), 200


@hr_bp.route('/payroll/runs/<string:run_id>', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def get_payroll_run(run_id):
    tenant_id = require_tenant_id()
    return jsonify(PayrollRunService.get(tenant_id, run_id)), 200


@hr_bp.route('/payroll/runs/<string:run_id>/finalize', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def finalize_payroll_run(run_id):
    tenant_id = require_tenant_id()
    actor_id = get_jwt().get('sub')
    return jsonify(PayrollRunService.finalize(
        tenant_id,
        run_id,
        actor_id=actor_id,
        farm_id=_get_farm_id_from_claims(),
    )), 200


@hr_bp.route('/payroll/runs/<string:run_id>/pay', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def pay_payroll_run(run_id):
    tenant_id = require_tenant_id()
    actor_id = get_jwt().get('sub')
    data = request.get_json(silent=True) or {}
    return jsonify(PayrollRunService.pay(
        tenant_id,
        run_id,
        actor_id=actor_id,
        payment_reference=data.get('payment_reference', data.get('paymentReference')),
        farm_id=_get_farm_id_from_claims(),
    )), 200


@hr_bp.route('/payroll', methods=['GET'])
@hr_bp.route('/payroll-records', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def list_payroll():
    tenant_id = require_tenant_id()

    return jsonify(HRService.list_payroll(tenant_id)), 200


@hr_bp.route('/staff/<staff_id>/offboard', methods=['POST'])
@hr_bp.route('/employees/<staff_id>/offboard', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def offboard_staff(staff_id):
    tenant_id, staff_pk = _tenant_and_staff(staff_id)
    employee = EmployeeOffboardingService.offboard(
        tenant_id, staff_pk, request.get_json(silent=True) or {}, actor_id=_actor_id(), ip_address=request.remote_addr,
    )
    return jsonify(EmployeeSerializer.serialize(employee)), 200


@hr_bp.route('/staff/<staff_id>', methods=['DELETE'])
@hr_bp.route('/employees/<staff_id>', methods=['DELETE'])
@jwt_required()
@role_required(Role.FARMER)
def delete_staff(staff_id):
    tenant_id, staff_pk = _tenant_and_staff(staff_id)
    EmployeeOffboardingService.delete(tenant_id, staff_pk, actor_id=_actor_id(), ip_address=request.remote_addr)
    return jsonify({'deleted': True, 'id': staff_pk}), 200


@hr_bp.route('/staff/<staff_id>/advances', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def list_staff_advances(staff_id):
    tenant_id, staff_pk = _tenant_and_staff(staff_id)
    employee, movements = EmployeeAdvanceService.history(tenant_id, staff_pk)
    return jsonify({
        'loan_balance': float(employee.loan_balance or 0),
        'monthly_deduction': float(employee.monthly_deduction or 0),
        'movements': [LoanMovementSerializer.serialize(movement) for movement in movements],
    }), 200


def _record_loan_movement(staff_id, record):
    tenant_id, staff_pk = _tenant_and_staff(staff_id)
    movement = record(tenant_id, staff_pk, request.get_json(silent=True) or {})
    return jsonify({
        'movement': LoanMovementSerializer.serialize(movement),
        'loan_balance': float(movement.balance_after),
    }), 201


@hr_bp.route('/staff/<staff_id>/advances', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def issue_staff_advance(staff_id):
    return _record_loan_movement(staff_id, lambda tenant_id, staff_pk, data: EmployeeAdvanceService.issue(
        tenant_id, staff_pk, data, actor_id=_actor_id(), farm_id=_get_farm_id_from_claims(),
    ))


@hr_bp.route('/staff/<staff_id>/advance-repayments', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def record_staff_advance_repayment(staff_id):
    return _record_loan_movement(staff_id, lambda tenant_id, staff_pk, data: EmployeeAdvanceService.repay(
        tenant_id, staff_pk, data, actor_id=_actor_id(),
    ))


@hr_bp.route('/payroll/runs/summary', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def payroll_run_summary():
    tenant_id = require_tenant_id()
    try:
        limit = min(max(int(request.args.get('limit', 24)), 1), 120)
    except (TypeError, ValueError):
        raise ApiError('VALIDATION_ERROR', 'limit must be a whole number.')
    return jsonify(PayrollSummaryService.summary(tenant_id, limit=limit)), 200


@hr_bp.route('/payroll/runs/<string:run_id>/payslips/<staff_id>.pdf', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def download_payslip(run_id, staff_id):
    tenant_id, staff_pk = _tenant_and_staff(staff_id)
    pdf, filename = PayslipService.render(tenant_id, run_id, staff_pk)
    return send_file(BytesIO(pdf), mimetype='application/pdf', as_attachment=True, download_name=filename)
