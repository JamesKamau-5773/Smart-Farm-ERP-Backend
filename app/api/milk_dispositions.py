from decimal import Decimal

from flask import Blueprint, g, jsonify, request
from flask_jwt_extended import get_jwt, get_jwt_identity, jwt_required

from app.models.user import Role
from app.services.milk_disposition_service import (
    MilkDispositionConflictError,
    MilkDispositionService,
    MilkDispositionValidationError,
)
from app.utils.decorators import role_required
from app.utils.jwt_payload import parse_public_int_id
from app.utils.api_errors import ErrorCode, error_response


milk_dispositions_bp = Blueprint('milk_dispositions', __name__)


def _tenant_id():
    value = getattr(g, 'tenant_id', None) or (get_jwt() or {}).get('tenant_id')
    try:
        return parse_public_int_id(str(value), 'tenant_')
    except (TypeError, ValueError):
        return None


@milk_dispositions_bp.route('/api/production/milk-dispositions', methods=['POST'])
@jwt_required()
@role_required(Role.FARM_HAND, Role.FARMER)
def create_milk_disposition():
    tenant_id = _tenant_id()
    if tenant_id is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Missing or invalid tenant in token.', status=400)
    try:
        payload = MilkDispositionService.record_calf_feeding(
            tenant_id=tenant_id,
            user_id=get_jwt_identity(),
            data=request.get_json(silent=True) or {},
        )
        return jsonify({'message': 'Calf feeding recorded successfully.', 'disposition': payload}), 201
    except MilkDispositionConflictError as exc:
        return error_response(ErrorCode.CONFLICT, str(exc), status=409)
    except MilkDispositionValidationError as exc:
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status=400)


@milk_dispositions_bp.route('/api/production/milk-dispositions', methods=['GET'])
@jwt_required()
@role_required(Role.FARM_HAND, Role.FARMER)
def list_milk_dispositions():
    tenant_id = _tenant_id()
    if tenant_id is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Missing or invalid tenant in token.', status=400)
    try:
        items = MilkDispositionService.list_dispositions(
            tenant_id=tenant_id,
            disposition_date=request.args.get('date'),
            calf_id=request.args.get('calf_id'),
        )
        # The list is unpaginated, so the total covers exactly these filters (date, calf_id).
        total_liters = round(sum(Decimal(str(item['liters'])) for item in items), 1)
        return jsonify({'items': items, 'count': len(items), 'total_liters': float(total_liters)}), 200
    except MilkDispositionValidationError as exc:
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status=400)
