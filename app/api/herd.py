from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from app.models.livestock import Cow
from app.models.user import Role
from app.services.cow_status_service import CowStatusService
from app.services.drying_question_service import DryingQuestionService
from app.utils.decorators import role_required
from app.utils.context import require_tenant_id

herd_bp = Blueprint('herd', __name__)


def _serialize_cow(cow: Cow, drying_questions: dict) -> dict:
    """
    Serializes a Cow object for API responses.

    The statuses come from CowStatusService, like those of every other animal endpoint.
    """
    status_fields = CowStatusService.compute_status_fields(cow, cow.tenant_id, drying_questions=drying_questions)
    return {
        'id': cow.id,
        'name': cow.name,
        'tag_number': cow.tag_number,
        'gender': cow.gender,
        'date_of_birth': cow.date_of_birth.isoformat() if cow.date_of_birth else None,
        'age_in_months': cow.age_in_months,
        'sire_name': cow.sire_name,

        **{key: status_fields[key] for key in (
            'milking_status', 'breeding_status', 'dry_date', 'has_calved', 'last_calving_date', 'last_calved', 'lastCalved',
            'drying', 'drying_question')},
        # Deprecated: the two statuses above in one value (Pregnant hides the milking status).
        "current_status": status_fields['current_status'],

        # We also return the underlying data for full context on the frontend.
        "pregnancy_status": cow.pregnancy_status,
        "due_date": cow.due_date.isoformat() if cow.due_date else None,

        # The old, potentially incorrect status. Can be used for comparison during
        # transition and then removed from the API response.
        "status": cow.status,
    }


@herd_bp.route('/cows', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_herd_list():
    """
    Returns a list of all cows for the tenant, with their statuses
    dynamically and accurately calculated.
    """
    tenant_id = require_tenant_id()

    # In a real app, you'd add pagination here.
    cows = Cow.query.filter_by(tenant_id=tenant_id).order_by(Cow.name).all()

    drying_questions = DryingQuestionService.on_farm(tenant_id)
    serialized_cows = [_serialize_cow(cow, drying_questions) for cow in cows]

    return jsonify(serialized_cows), 200
