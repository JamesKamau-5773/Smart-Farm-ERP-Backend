"""The farm's notifications for the signed-in user: list, mark one read, mark all read.

Read state is per user. Access: action ``notifications.view``; each person gets only the kinds they can
act on (app/services/notification_audience.py).
"""
from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from app.services.access_policy import NOTIFICATIONS_VIEW
from app.services.notification_service import NotificationService
from app.utils.context import require_tenant_id
from app.utils.current_user import live_user
from app.utils.decorators import require_tenant_context, requires
from app.utils.pagination import page_params

notifications_bp = Blueprint('notifications', __name__)


@notifications_bp.route('', methods=['GET'])
@jwt_required()
@require_tenant_context
@requires(NOTIFICATIONS_VIEW)
def list_notifications():
    page, per_page = page_params()
    return jsonify(NotificationService.list_for(require_tenant_id(), live_user(), page, per_page)), 200


@notifications_bp.route('/read-all', methods=['PATCH'])
@jwt_required()
@require_tenant_context
@requires(NOTIFICATIONS_VIEW)
def mark_all_notifications_read():
    return jsonify(NotificationService.mark_all_read(require_tenant_id(), live_user())), 200


@notifications_bp.route('/<int:notification_id>/read', methods=['PATCH'])
@jwt_required()
@require_tenant_context
@requires(NOTIFICATIONS_VIEW)
def mark_notification_read(notification_id: int):
    return jsonify(NotificationService.mark_read(require_tenant_id(), live_user(), notification_id)), 200
