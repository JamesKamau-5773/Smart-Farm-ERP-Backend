"""Drying: the farm's list, confirming a cow is dried, and answering that she is still milked."""
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app.models.user import Role
from app.repositories.user_repo import UserRepository
from app.services.access_policy import HERD_ANIMAL_DRY_OFF
from app.services.animal_timeline_view import serialize_events
from app.services.cow_status_service import CowStatusService
from app.services.dry_off_service import DryOffService
from app.services.drying_board_service import DryingBoardService
from app.services.drying_question_service import DryingQuestionService
from app.utils.context import require_tenant_id
from app.utils.current_user import live_user
from app.utils.decorators import requires, role_required
from app.utils.pagination import page_params
from app.utils.user_display import name_for_user

drying_bp = Blueprint('drying', __name__)


@drying_bp.route('/api/herd/drying', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND, Role.VET)  # As GET /api/herd.
def list_drying():
    page, per_page = page_params()
    state = DryingBoardService.parse_state(request.args.get('state'))
    return jsonify(DryingBoardService.page(require_tenant_id(), state, page, per_page)), 200


@drying_bp.route('/api/animals/<int:cow_id>/dry-off', methods=['POST'])
@jwt_required()
@requires(HERD_ANIMAL_DRY_OFF)
def confirm_dry_off(cow_id):
    tenant_id = require_tenant_id()
    data = request.get_json(silent=True)
    cow, event = DryOffService.confirm(tenant_id, cow_id, data if isinstance(data, dict) else {}, live_user().id)
    return jsonify({
        'message': 'Drying confirmed.',
        'animal': {'id': cow.id, 'tag_number': cow.tag_number, 'name': cow.name,
                   **CowStatusService.compute_status_fields(cow, tenant_id)},
        'event': serialize_events([event], tenant_id)[0],
    }), 200


@drying_bp.route('/api/animals/<int:cow_id>/still-milking', methods=['POST'])
@jwt_required()
@requires(HERD_ANIMAL_DRY_OFF)
def confirm_still_milking(cow_id):
    tenant_id = require_tenant_id()
    answer = DryOffService.still_milking(tenant_id, cow_id, live_user().id)
    person = UserRepository.by_ids({answer.answered_by} - {None}, tenant_id).get(answer.answered_by)
    return jsonify({
        'message': 'Saved: she is still milked.',
        'cow_id': answer.cow_id,
        'answered_at': answer.answered_at.isoformat(),
        'answered_by': {'id': person.id, 'name': name_for_user(person)} if person else None,
        'hidden_until': DryingQuestionService.hidden_until(answer).isoformat(),
    }), 200
