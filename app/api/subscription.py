"""The farm's subscription payments by M-Pesa.

POST /api/subscription/payments   {plan, phone?} + Idempotency-Key: push the payment prompt (202)

Logic lives in app/services/subscription_checkout.py; who may pay is the subscription.pay
capability and the subscription gate (app/services/subscription_access_policy.py).
"""
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app import db, limiter
from app.models.tenant import Tenant
from app.services import subscription_checkout
from app.services.access_policy import SUBSCRIPTION_PAY
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import require_tenant_id
from app.utils.current_user import require_current_user
from app.utils.decorators import requires
from app.utils.rate_limiting import authenticated_user_key

subscription_bp = Blueprint('subscription', __name__)


def _body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


@subscription_bp.route('/payments', methods=['POST'])
@jwt_required()
@requires(SUBSCRIPTION_PAY)
@limiter.limit('5 per 10 minutes', key_func=authenticated_user_key)
def start_payment():
    if not (request.headers.get('Idempotency-Key') or '').strip():
        return error_response(ErrorCode.INVALID_IDEMPOTENCY_KEY, 'The Idempotency-Key header is required.', status=422)
    body = _body()
    tenant = db.session.get(Tenant, require_tenant_id())
    payment = subscription_checkout.start_payment(require_current_user(), tenant, plan=body.get('plan'),
                                                  phone=body.get('phone'))
    return jsonify({'payment': subscription_checkout.describe(payment)}), 202
