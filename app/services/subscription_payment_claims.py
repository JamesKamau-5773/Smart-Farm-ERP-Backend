"""Subscription payments made by M-Pesa outside the app, confirmed by the platform admin.

While in-app M-Pesa is paused, a farm sends the money by paybill, Buy Goods or Send Money (the
instructions come from config, app/services/subscription_manual_payment_settings.py) and enters
its M-Pesa confirmation code. That is a claim: it credits no time. The platform admin checks the
code in M-Pesa and approves it, which writes the ledger PAYMENT through
``subscription_payments.record_payment`` (the one path by which money extends a subscription),
or rejects it with a reason the farm sees.

What was owed is frozen on the claim when it is made (tier, active animals, price table, amount
for the plan), so a later herd or price change does not move it. One PENDING claim per farm; a
code is claimed once unless the earlier claim was rejected (unique indexes enforce both).
"""
from __future__ import annotations

import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import List, Optional

from sqlalchemy.exc import IntegrityError

from app import db
from app.models.subscription import ClaimStatus, SubscriptionPaymentClaim
from app.models.tenant import Tenant
from app.services import subscription_manual_payment_settings as settings
from app.services import subscription_service as subscriptions
from app.services.audit_service import record_audit
from app.services.subscription_payments import (
    PaymentRefused, effective_at_for, record_payment, reference_taken,
)
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_today, utc_now
from app.utils.jwt_payload import public_tenant_id

log = logging.getLogger(__name__)

SOURCE = 'manual_mpesa_claim'
MPESA_CODE = re.compile(r'^[A-Z0-9]{10}$')
MIN_REASON_LENGTH = 10
LIST_LIMIT = 100


# -- reading the request --------------------------------------------------------------------------

def _invalid(field: str, message: str, reason: str = 'invalid') -> ApiError:
    return ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields={field: reason})


def _code(value) -> str:
    code = re.sub(r'\s+', '', value).upper() if isinstance(value, str) else ''
    if not code:
        raise _invalid('mpesa_code', 'mpesa_code is required: the code in the M-Pesa message.', 'required')
    if not MPESA_CODE.match(code):
        raise _invalid('mpesa_code', 'mpesa_code must be the 10 letters and numbers in the M-Pesa message.')
    return code


def _amount(value) -> Decimal:
    try:
        amount = Decimal(str(value)) if isinstance(value, (int, str)) and not isinstance(value, bool) else None
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount <= 0 or amount != amount.to_integral_value():
        raise _invalid('amount_kes', 'amount_kes must be the whole number of shillings sent.')
    return amount


def _paid_on(value) -> date:
    if value in (None, ''):
        return farm_today()
    try:
        day = date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        day = None
    if day is None:
        raise _invalid('paid_on', 'paid_on must be a date (YYYY-MM-DD).')
    if day > farm_today():
        raise _invalid('paid_on', 'paid_on cannot be in the future.')
    return day


# -- the farm -------------------------------------------------------------------------------------

def pending_for(tenant_id: int) -> Optional[SubscriptionPaymentClaim]:
    return SubscriptionPaymentClaim.query.filter_by(tenant_id=tenant_id, status=ClaimStatus.PENDING).first()


def _code_claimed(code: str) -> bool:
    return db.session.query(SubscriptionPaymentClaim.id).filter(
        SubscriptionPaymentClaim.mpesa_code == code, SubscriptionPaymentClaim.status != ClaimStatus.REJECTED,
    ).first() is not None


def _pending_refusal(claim: SubscriptionPaymentClaim) -> ApiError:
    return ApiError(ErrorCode.PAYMENT_CLAIM_PENDING,
                    'This farm already has an M-Pesa payment waiting to be confirmed.', 409,
                    details={'claim_id': claim.id})


def _duplicate_code() -> ApiError:
    return ApiError(ErrorCode.PAYMENT_CLAIM_DUPLICATE_CODE,
                    'This M-Pesa code is already recorded or waiting to be confirmed.', 409,
                    fields={'mpesa_code': 'duplicate'})


def submit(user, tenant: Tenant, *, plan, mpesa_code, amount_kes, paid_on=None) -> SubscriptionPaymentClaim:
    """Records the farm's claim (PENDING), or ApiError. Credits no time."""
    settings.require_instructions(tenant.farm_code)
    months = subscriptions.months_for_plan(plan)
    code = _code(mpesa_code)
    amount = _amount(amount_kes)
    day = _paid_on(paid_on)
    pending = pending_for(tenant.id)
    if pending is not None:
        raise _pending_refusal(pending)
    if reference_taken(code) or _code_claimed(code):
        raise _duplicate_code()
    quote = subscriptions.quote(tenant, months, day=day)
    if amount < quote.amount_kes:
        raise ApiError(ErrorCode.PAYMENT_CLAIM_BELOW_QUOTE, 'The amount is less than the price of the plan.', 422,
                       details={'quoted_amount_kes': subscriptions.json_kes(quote.amount_kes)},
                       fields={'amount_kes': 'below_quote'})
    claim = SubscriptionPaymentClaim(
        tenant_id=tenant.id, submitted_by_user_id=user.id, plan=plan, months=months, amount_kes=amount,
        quoted_amount_kes=quote.amount_kes, tier=quote.tier.name, active_cows=quote.active_cows,
        price_table_date=quote.table.effective_from, mpesa_code=code, paid_on=day, status=ClaimStatus.PENDING,
    )
    db.session.add(claim)
    try:
        db.session.flush()
    except IntegrityError:   # a concurrent claim won the race for the farm or the code
        db.session.rollback()
        pending = pending_for(tenant.id)
        raise _pending_refusal(pending) if pending else _duplicate_code()
    _audit('SUBSCRIPTION_PAYMENT_CLAIM_SUBMITTED', claim, user_id=user.id)
    db.session.commit()
    log.info('subscription payment claim submitted', extra={
        'event': 'subscription.claim_submitted', 'claim_id': claim.id, 'tenant_id': tenant.id, 'plan': plan})
    return claim


def for_farm(tenant_id: int) -> List[SubscriptionPaymentClaim]:
    return (SubscriptionPaymentClaim.query.filter_by(tenant_id=tenant_id)
            .order_by(SubscriptionPaymentClaim.created_at.desc(), SubscriptionPaymentClaim.id.desc())
            .limit(LIST_LIMIT).all())


# -- the platform admin ---------------------------------------------------------------------------

def queue(status: Optional[str]) -> List[SubscriptionPaymentClaim]:
    """Claims for the platform admin: PENDING by default, oldest first so none waits longest."""
    status = (status or ClaimStatus.PENDING).upper()
    if status not in ClaimStatus.ALL:
        raise _invalid('status', 'status must be PENDING, APPROVED or REJECTED.')
    order = (SubscriptionPaymentClaim.created_at.asc() if status == ClaimStatus.PENDING
             else SubscriptionPaymentClaim.created_at.desc())
    return SubscriptionPaymentClaim.query.filter_by(status=status).order_by(order).limit(LIST_LIMIT).all()


def _locked_pending(claim_id: int) -> SubscriptionPaymentClaim:
    claim = (SubscriptionPaymentClaim.query.filter_by(id=claim_id)
             .with_for_update().populate_existing().first())
    if claim is None:
        raise ApiError(ErrorCode.NOT_FOUND, 'Payment not found.', 404)
    if claim.status != ClaimStatus.PENDING:
        raise ApiError(ErrorCode.PAYMENT_CLAIM_ALREADY_DECIDED, 'This payment was already confirmed or rejected.',
                       409, details={'status': claim.status})
    return claim


def _decide(claim: SubscriptionPaymentClaim, admin, status: str) -> None:
    claim.status = status
    claim.decided_by_user_id = admin.id
    claim.decided_at = utc_now()


def approve(admin, claim_id: int) -> SubscriptionPaymentClaim:
    """Writes the ledger PAYMENT for the claim's code and marks it APPROVED (one transaction)."""
    claim = _locked_pending(claim_id)
    tenant = db.session.get(Tenant, claim.tenant_id)
    quote = subscriptions.frozen_quote(price_table_date=claim.price_table_date, tier=claim.tier,
                                       active_cows=claim.active_cows, months=claim.months,
                                       amount_kes=claim.quoted_amount_kes)
    try:
        entry = record_payment(tenant, amount_kes=claim.amount_kes, months=claim.months, reference=claim.mpesa_code,
                               effective_at=effective_at_for(claim.paid_on), user_id=admin.id,
                               actor={'source': SOURCE, 'claim_id': claim.id}, quote=quote)
    except PaymentRefused:
        db.session.rollback()
        raise _duplicate_code()
    _decide(claim, admin, ClaimStatus.APPROVED)
    claim.ledger_entry_id = entry.id
    db.session.commit()
    log.info('subscription payment claim approved', extra={
        'event': 'subscription.claim_approved', 'claim_id': claim.id, 'tenant_id': claim.tenant_id,
        'entry_id': entry.id})
    return claim


def reject(admin, claim_id: int, *, reason) -> SubscriptionPaymentClaim:
    """Marks the claim REJECTED with the reason the farm sees; credits nothing."""
    reason = reason.strip() if isinstance(reason, str) else ''
    if len(reason) < MIN_REASON_LENGTH:
        raise _invalid('reason', f'reason must say why, in at least {MIN_REASON_LENGTH} characters.')
    claim = _locked_pending(claim_id)
    _decide(claim, admin, ClaimStatus.REJECTED)
    claim.reject_reason = reason
    _audit('SUBSCRIPTION_PAYMENT_CLAIM_REJECTED', claim, user_id=admin.id)
    db.session.commit()
    log.info('subscription payment claim rejected', extra={
        'event': 'subscription.claim_rejected', 'claim_id': claim.id, 'tenant_id': claim.tenant_id})
    return claim


# -- shared ---------------------------------------------------------------------------------------

def _audit(action: str, claim: SubscriptionPaymentClaim, *, user_id: int) -> None:
    """Ids, amounts, the code and the decision; no personal data."""
    record_audit(
        user_id=user_id, action=action, entity_type='Tenant', entity_id=claim.tenant_id, old_value=None,
        new_value={'claim_id': claim.id, 'status': claim.status, 'plan': claim.plan, 'months': claim.months,
                   'amount_kes': str(claim.amount_kes), 'quoted_amount_kes': str(claim.quoted_amount_kes),
                   'mpesa_code': claim.mpesa_code, 'paid_on': claim.paid_on.isoformat(),
                   'reason': claim.reject_reason, 'source': SOURCE},
        ip_address=None,
    )


def describe(claim: SubscriptionPaymentClaim, *, with_farm: bool = False) -> dict:
    """The API's payment claim object; ``with_farm`` adds the farm for the platform admin."""
    body = {
        'id': claim.id,
        'status': claim.status,
        'plan': claim.plan,
        'months': claim.months,
        'amount_kes': subscriptions.json_kes(Decimal(claim.amount_kes)),
        'quoted_amount_kes': subscriptions.json_kes(Decimal(claim.quoted_amount_kes)),
        'tier': claim.tier,
        'active_cows': claim.active_cows,
        'mpesa_code': claim.mpesa_code,
        'paid_on': claim.paid_on.isoformat(),
        'reject_reason': claim.reject_reason,
        'created_at': subscriptions.iso_instant(claim.created_at),
        'decided_at': subscriptions.iso_instant(claim.decided_at),
    }
    if with_farm:
        tenant = db.session.get(Tenant, claim.tenant_id)
        body['farm'] = {'id': public_tenant_id(tenant.id), 'name': tenant.name, 'farm_code': tenant.farm_code}
    return body
