from flask import Blueprint, request, jsonify
from flask_jwt_extended import get_jwt_identity, jwt_required

from app.models.user import Role
from app.services.breeding_service import BreedingService
from app.services.access_policy import BREEDING_HEAT_OBSERVATION_CREATE, BREEDING_HEATS_DUE_VIEW
from app.utils.decorators import requires, role_required, require_tenant_context
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import require_tenant_id

breeding_bp = Blueprint('breeding', __name__)


@breeding_bp.route('/heat-observations', methods=['POST'])
@jwt_required()
@require_tenant_context
@requires(BREEDING_HEAT_OBSERVATION_CREATE)
def record_heat_observation():
    """Not behind the breeding page: ``breeding.heat_observation.create`` decides (farm hands included)."""
    tenant_id = require_tenant_id()
    return jsonify(BreedingService.record_heat_observation(tenant_id, get_jwt_identity(), request.get_json() or {})), 201


@breeding_bp.route('/heat-observations', methods=['GET'])
@jwt_required()
@require_tenant_context
@role_required(Role.FARMER, Role.FARM_HAND, Role.VET)
def list_heat_observations():
    tenant_id = require_tenant_id()
    return jsonify(BreedingService.list_heat_observations(tenant_id, request.args.get('cow_id'))), 200


@breeding_bp.route('/heats-due', methods=['GET'])
@jwt_required()
@require_tenant_context
@requires(BREEDING_HEATS_DUE_VIEW)
def list_heats_due():
    """Cows whose predicted heat window is open or opens within ``days`` days (default 7, at most 30).
    Not behind the breeding page: ``breeding.heats_due.view`` decides (farm hands included)."""
    from app.services.heat_alert_service import HeatAlertService, parse_days

    return jsonify(HeatAlertService.heats_due(require_tenant_id(), parse_days(request.args.get('days')))), 200


@breeding_bp.route('/insemination/<int:log_id>/outcome', methods=['PATCH'])
@jwt_required()
@require_tenant_context
@role_required(Role.FARMER, Role.VET)
def update_insemination_outcome(log_id):
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    return jsonify(BreedingService.update_insemination_outcome(tenant_id, log_id, data, get_jwt_identity())), 200


@breeding_bp.route('/calving', methods=['POST'])
@breeding_bp.route('/cows/<int:cow_id>/calving', methods=['POST'])
@jwt_required()
@require_tenant_context
@role_required(Role.FARMER, Role.FARM_HAND, Role.VET)
def record_calving(cow_id=None):
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    cow_identifier = cow_id or data.get('cow_id') or data.get('cowId') or data.get('animal_id')
    if not cow_identifier:
        return error_response(ErrorCode.VALIDATION_ERROR, "cow_id is required.", status=400)

    created_by = get_jwt_identity()
    try:
        created_by = int(created_by) if created_by is not None else None
    except (TypeError, ValueError):
        created_by = None

    from app.services.calving_service import CalvingService
    response_payload, status_code = CalvingService.record_calving(
        tenant_id=tenant_id,
        cow_id_or_tag=cow_identifier,
        data=data,
        user_id=created_by,
    )
    return jsonify(response_payload), status_code
