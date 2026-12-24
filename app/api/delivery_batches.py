from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from app.models.user import Role
from app.services.delivery_batch_service import DeliveryBatchService
from app.services.delivery_form import DeliveryForm
from app.services.request_scope import FarmScope
from app.utils.context import require_tenant_id
from app.utils.decorators import role_required

delivery_batches_bp = Blueprint('delivery_batches', __name__, url_prefix='/api/finance/deliveries/batch')

# Whoever may record a single delivery (POST /api/finance/deliveries) may record several.


@delivery_batches_bp.route('', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def delivery_batch_form():
    return jsonify(DeliveryForm.for_all(require_tenant_id(), request.args.get('date'))), 200


@delivery_batches_bp.route('', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def save_delivery_batch():
    scope = FarmScope.from_request()
    return jsonify(DeliveryBatchService.save(
        scope.tenant_id, request.get_json(silent=True), get_jwt_identity(), farm_id=scope.farm_id)), 201
