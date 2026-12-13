"""The farm's subscription payments by M-Pesa.

POST /api/subscription/payments   {plan, phone?} + Idempotency-Key: push the payment prompt (202)
GET  /api/subscription/payments/<id>   one of the farm's payments (a stuck one is queried, at most every 30 s)
POST /api/subscription/mpesa/callback/<token>   Safaricom's STK callback (no session)

Paying by M-Pesa outside the app (app/services/subscription_payment_claims.py):
GET  /api/subscription/manual-payments   where to send the money, and the farm's claims
POST /api/subscription/manual-payments   {plan, mpesa_code, amount_kes, paid_on?}: the farm's M-Pesa code (201)
GET  /api/subscription/admin/payment-claims?status=   platform admin: claims to check (PENDING by default)
POST /api/subscription/admin/payment-claims/<id>/approve   platform admin: record the payment
POST /api/subscription/admin/payment-claims/<id>/reject    platform admin: {reason}

Logic lives in app/services/subscription_checkout.py; who may pay is the subscription.pay
capability and the subscription gate (app/services/subscription_access_policy.py).
"""
import hmac
import logging

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app import db, limiter
from app.models.subscription import SubscriptionPaymentRequest
from app.models.tenant import Tenant
from app.services import daraja_client, subscription_checkout, subscription_payment_claims, subscription_settlement
from app.services import subscription_manual_payment_settings as manual_settings
from app.services import subscription_mpesa_settings as mpesa_settings
from app.services.access_policy import SUBSCRIPTION_PAY
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import require_tenant_id
from app.utils.current_user import require_current_user
from app.utils.decorators import platform_admin_required, requires
from app.utils.rate_limiting import authenticated_user_key

log = logging.getLogger(__name__)
subscription_bp = Blueprint('subscription', __name__)
# What Safaricom expects back, whatever the callback said.
CALLBACK_ACKNOWLEDGEMENT = {'ResultCode': 0, 'ResultDesc': 'Accepted'}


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


@subscription_bp.route('/payments/<int:payment_id>', methods=['GET'])
@jwt_required()
@requires(SUBSCRIPTION_PAY)
def get_payment(payment_id):
    payment = SubscriptionPaymentRequest.query.filter_by(id=payment_id, tenant_id=require_tenant_id()).first()
    if payment is None:
        return error_response(ErrorCode.NOT_FOUND, 'Payment not found.', status=404)
    return jsonify({'payment': subscription_checkout.describe(subscription_settlement.refresh(payment))}), 200


def _callback_allowed(token: str) -> bool:
    expected = mpesa_settings.callback_token()
    if not expected or not hmac.compare_digest(token.encode('utf-8'), expected.encode('utf-8')):
        return False
    allowed_ips = mpesa_settings.callback_allowed_ips()
    return not allowed_ips or request.remote_addr in allowed_ips


@subscription_bp.route('/mpesa/callback/<token>', methods=['POST'])
def mpesa_callback(token):
    """A wrong token (or, with the optional allowlist, a wrong IP) is a 404 and changes nothing.
    Otherwise Safaricom always gets its acknowledgement; the body is never logged."""
    if not _callback_allowed(token):
        return error_response(ErrorCode.NOT_FOUND, 'Resource not found.', status=404)
    callback = daraja_client.parse_stk_callback(request.get_json(silent=True))
    if callback is None:
        log.warning('subscription payment callback unreadable', extra={'event': 'subscription.callback_unreadable'})
        return jsonify(CALLBACK_ACKNOWLEDGEMENT), 200
    try:
        subscription_settlement.handle_callback(callback)
    except Exception:   # the reconcile job settles it; Safaricom must still get its answer
        db.session.rollback()
        log.exception('subscription payment callback failed', extra={'event': 'subscription.callback_failed'})
    return jsonify(CALLBACK_ACKNOWLEDGEMENT), 200


@subscription_bp.route('/manual-payments', methods=['GET'])
@jwt_required()
@requires(SUBSCRIPTION_PAY)
def list_manual_payments():
    tenant = db.session.get(Tenant, require_tenant_id())
    claims = subscription_payment_claims.for_farm(tenant.id)
    return jsonify({
        'instructions': manual_settings.instructions_for(tenant.farm_code),
        # Whether the in-app M-Pesa prompt (POST /payments) is set up, so the page shows one way to pay.
        'prompt_available': mpesa_settings.is_configured(),
        'claims': [subscription_payment_claims.describe(claim) for claim in claims],
    }), 200


@subscription_bp.route('/manual-payments', methods=['POST'])
@jwt_required()
@requires(SUBSCRIPTION_PAY)
@limiter.limit('10 per hour', key_func=authenticated_user_key)
def submit_manual_payment():
    body = _body()
    tenant = db.session.get(Tenant, require_tenant_id())
    claim = subscription_payment_claims.submit(
        require_current_user(), tenant, plan=body.get('plan'), mpesa_code=body.get('mpesa_code'),
        amount_kes=body.get('amount_kes'), paid_on=body.get('paid_on'))
    return jsonify({'claim': subscription_payment_claims.describe(claim)}), 201


@subscription_bp.route('/admin/payment-claims', methods=['GET'])
@platform_admin_required
def list_payment_claims():
    claims = subscription_payment_claims.queue(request.args.get('status'))
    return jsonify({'claims': [subscription_payment_claims.describe(claim, with_farm=True) for claim in claims]}), 200


@subscription_bp.route('/admin/payment-claims/<int:claim_id>/approve', methods=['POST'])
@platform_admin_required
def approve_payment_claim(claim_id):
    claim = subscription_payment_claims.approve(require_current_user(), claim_id)
    return jsonify({'claim': subscription_payment_claims.describe(claim, with_farm=True)}), 200


@subscription_bp.route('/admin/payment-claims/<int:claim_id>/reject', methods=['POST'])
@platform_admin_required
def reject_payment_claim(claim_id):
    claim = subscription_payment_claims.reject(require_current_user(), claim_id, reason=_body().get('reason'))
    return jsonify({'claim': subscription_payment_claims.describe(claim, with_farm=True)}), 200
