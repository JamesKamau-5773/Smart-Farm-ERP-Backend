"""Starting a subscription payment: an M-Pesa STK push to the payer's phone.

The amount comes from ``subscription_service.quote`` and is frozen on the request with the tier,
the active animals and the price table, so the answer is checked against what was asked. One
PENDING request per farm: starting while one is pending queries it first (once it is 2 minutes
old) and refuses with SUBSCRIPTION_PAYMENT_PENDING only if it is still pending. Who may pay, and
in which statuses, is decided by the gate and the subscription.pay capability, not here.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app import db
from app.models.subscription import PaymentStatus, SubscriptionPaymentRequest
from app.models.tenant import Tenant
from app.services import daraja_client
from app.services import subscription_mpesa_settings as settings
from app.services import subscription_prices as prices
from app.services import subscription_service as subscriptions
from app.services import subscription_settlement as settlement
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import utc_now
from app.utils.masking import mask_phone
from app.utils.phone import is_kenyan_mobile, to_wa_id, try_to_e164
from app.utils.secret_hashing import hash_secret

log = logging.getLogger(__name__)

PHONE_HASH_PURPOSE = 'subscription-payment-phone'
TRANSACTION_DESCRIPTION = 'Subscription'
NO_RESPONSE = 'NO_RESPONSE'   # result code when Daraja could not be reached


def _months(plan) -> int:
    months = prices.PLAN_MONTHS.get(plan if isinstance(plan, str) else None)
    if months is None:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'plan must be MONTHLY or YEARLY.', 400, fields={'plan': 'invalid'})
    return months


def _payer_phone(user, phone) -> str:
    """The phone to prompt, E.164: the one given, else the payer's verified phone. Any Kenyan
    mobile number; whether M-Pesa can prompt it is Daraja's answer."""
    if phone not in (None, ''):
        e164 = try_to_e164(phone) if isinstance(phone, str) else None
    elif getattr(user, 'phone_verified', False) and user.phone_number:
        e164 = user.phone_number
    else:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'phone is required: enter the M-Pesa number to pay from.', 400,
                       fields={'phone': 'required'})
    if not is_kenyan_mobile(e164):
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'phone must be a Kenyan mobile number.', 400,
                       fields={'phone': 'invalid'})
    return e164


def _pending_refusal(request: SubscriptionPaymentRequest) -> ApiError:
    return ApiError(ErrorCode.SUBSCRIPTION_PAYMENT_PENDING,
                    "A payment for this farm is already waiting for an answer on the payer's phone.", 409,
                    details={'payment_id': request.id})


def _clear_pending(tenant_id: int) -> None:
    pending = settlement.pending_for(tenant_id)
    if pending is not None and settlement.refresh(pending, throttle=False).status == PaymentStatus.PENDING:
        raise _pending_refusal(pending)


def _open_request(tenant: Tenant, user, *, plan: str, months: int, e164: str) -> SubscriptionPaymentRequest:
    quote = subscriptions.quote(tenant, months)
    request = SubscriptionPaymentRequest(
        tenant_id=tenant.id, requested_by_user_id=user.id, plan=plan, months=months, amount_kes=quote.amount_kes,
        tier=quote.tier.name, active_cows=quote.active_cows, price_table_date=quote.table.effective_from,
        phone_masked=mask_phone(e164), phone_hash=hash_secret(e164, purpose=PHONE_HASH_PURPOSE),
        account_reference=tenant.farm_code, status=PaymentStatus.PENDING,
    )
    db.session.add(request)
    try:
        # Committed before the push: the one-PENDING-per-farm index stops a concurrent second push.
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        pending = settlement.pending_for(tenant.id)
        raise _pending_refusal(pending) if pending else ApiError(ErrorCode.CONFLICT, 'Try again.', 409)
    return request


def _refused(request: SubscriptionPaymentRequest, result_code: Optional[str]) -> None:
    request.status = PaymentStatus.FAILED
    request.result_code = (result_code or NO_RESPONSE)[:20]
    request.completed_at = utc_now()
    db.session.commit()


def start_payment(user, tenant: Tenant, *, plan, phone=None) -> SubscriptionPaymentRequest:
    """Pushes the payment prompt; returns the PENDING request (202), or ApiError."""
    credentials = settings.credentials()
    months = _months(plan)
    e164 = _payer_phone(user, phone)
    _clear_pending(tenant.id)
    request = _open_request(tenant, user, plan=plan, months=months, e164=e164)
    try:
        accepted = daraja_client.stk_push(
            credentials, phone=to_wa_id(e164), amount=int(request.amount_kes),
            account_reference=request.account_reference, description=TRANSACTION_DESCRIPTION,
            callback_url=settings.callback_url(),
        )
    except daraja_client.DarajaRejected as rejected:
        _refused(request, rejected.code)
        log.warning('subscription payment refused by M-Pesa', extra={
            'event': 'subscription.payment_refused', 'payment_id': request.id, 'result_code': rejected.code,
            'phone': request.phone_masked})
        if rejected.code == daraja_client.INVALID_PHONE:
            raise ApiError(ErrorCode.MPESA_PHONE_REJECTED, 'M-Pesa cannot send a payment prompt to this number.',
                           422, fields={'phone': 'not_mpesa'})
        raise ApiError(ErrorCode.MPESA_REQUEST_FAILED, 'M-Pesa did not accept the payment request.', 502)
    except daraja_client.DarajaUnavailable:
        _refused(request, NO_RESPONSE)
        log.warning('subscription payment: M-Pesa unreachable', extra={
            'event': 'subscription.payment_unreachable', 'payment_id': request.id, 'phone': request.phone_masked})
        raise ApiError(ErrorCode.MPESA_REQUEST_FAILED, 'M-Pesa could not be reached.', 502)
    request.checkout_request_id = accepted.checkout_request_id
    request.merchant_request_id = accepted.merchant_request_id
    db.session.commit()
    log.info('subscription payment started', extra={
        'event': 'subscription.payment_started', 'payment_id': request.id, 'tenant_id': tenant.id,
        'plan': plan, 'phone': request.phone_masked})
    return request


def describe(request: SubscriptionPaymentRequest) -> dict:
    """The API's payment object."""
    return {
        'id': request.id,
        'status': request.status,
        'plan': request.plan,
        'months': request.months,
        'amount_kes': subscriptions.json_kes(request.amount_kes),
        'tier': request.tier,
        'active_cows': request.active_cows,
        'phone': request.phone_masked,
        'account_reference': request.account_reference,
        'result_code': request.result_code,
        'created_at': subscriptions.iso_instant(request.created_at),
        'completed_at': subscriptions.iso_instant(request.completed_at),
    }
