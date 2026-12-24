from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app.models.user import Role
from app.services import calving_choices
from app.services.access_policy import HERD_CALVING_UNDO
from app.services.calving_undo_service import CalvingUndoService
from app.services.calving_view import calving_details
from app.services.cow_status_service import CowStatusService
from app.utils.context import require_tenant_id
from app.utils.current_user import live_user
from app.utils.decorators import requires, role_required

calvings_bp = Blueprint('calvings', __name__)


@calvings_bp.route('/api/animals/calving-options', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND, Role.VET)  # As recording a calving.
def calving_options():
    return jsonify(calving_choices.choices()), 200


@calvings_bp.route('/api/animals/<int:mother_id>/calvings/<int:calving_id>/undo', methods=['POST'])
@jwt_required()
@requires(HERD_CALVING_UNDO)
def undo_calving(mother_id, calving_id):
    tenant_id = require_tenant_id()
    data = request.get_json(silent=True)
    calving = CalvingUndoService.undo(tenant_id, mother_id, calving_id, data if isinstance(data, dict) else {},
                                      live_user().id)
    mother = calving.mother
    return jsonify({
        'message': 'Calving undone.',
        'calving': calving_details(calving),
        'mother': {
            'id': mother.id, 'tag_number': mother.tag_number, 'name': mother.name,
            'due_date': mother.due_date.isoformat() if mother.due_date else None,
            **CowStatusService.compute_status_fields(mother, tenant_id),
        },
    }), 200
