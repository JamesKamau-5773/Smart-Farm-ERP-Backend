"""GET and PATCH /api/farm/settings: the settings of the session's farm."""
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app.services.access_policy import FARM_SETTINGS_UPDATE
from app.services.farm_settings_service import FarmSettingsService
from app.services.request_scope import FarmScope
from app.utils.decorators import requires

farm_settings_bp = Blueprint('farm_settings', __name__)


@farm_settings_bp.route('/api/farm/settings', methods=['GET'])
@jwt_required()
def get_farm_settings():
    return jsonify(FarmSettingsService.describe(FarmSettingsService.active_farm(FarmScope.from_request()))), 200


@farm_settings_bp.route('/api/farm/settings', methods=['PATCH'])
@jwt_required()
@requires(FARM_SETTINGS_UPDATE)
def update_farm_settings():
    farm = FarmSettingsService.active_farm(FarmScope.from_request())
    return jsonify(FarmSettingsService.update(farm, request.get_json(silent=True) or {})), 200
