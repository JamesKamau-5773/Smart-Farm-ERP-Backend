"""Settling a subscription payment request: from PENDING to a definite answer.

A request is settled only on a definite answer from the server's own STK query (the callback
is a hint that triggers one). Each change happens with the request row locked, so a duplicate
callback, a status poll and the reconcile job can race and the farm is credited once: only a
PENDING request is ever settled. Money reaches the ledger only through
``subscription_payments.record_payment``.

* PAID: the amount asked was paid; one ledger PAYMENT counting from the M-Pesa transaction time
  (callback) or the request's start (settled by query).
* AMOUNT_MISMATCH: paid, but not the amount asked: no time added, an audit row, listed by
  ``flask subscription reconcile`` and ``status`` for settlement by hand.
* FAILED: Daraja's definite failure (cancelled, timed out on the phone, ...).
* EXPIRED: no definite answer 24 hours after the start.

A success callback that matches no request is stored as an UnmatchedMpesaPayment (once per
receipt) for settlement by hand; it never credits time.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy.dialects.postgresql import insert

from app import db
from app.models.subscription import (
    LedgerKind, PaymentStatus, SubscriptionLedgerEntry, SubscriptionPaymentRequest, UnmatchedMpesaPayment,
)
from app.models.tenant import Tenant
from app.services import daraja_client
from app.services import subscription_mpesa_settings as settings
from app.services import subscription_service as subscriptions
from app.services.audit_service import record_audit
from app.services.daraja_client import QueryOutcome
from app.services.subscription_payments import PaymentRefused, record_payment
from app.services.subscription_service import Quote
from app.utils.clock import utc_now

log = logging.getLogger(__name__)

QUERY_AFTER = timedelta(minutes=2)       # a PENDING request may be queried this long after its start
QUERY_INTERVAL = timedelta(seconds=30)   # at most one query per request this often (status polls)
EXPIRE_AFTER = timedelta(hours=24)       # no definite answer by then: EXPIRED

SOURCE = 'mpesa_stk'
AMOUNT_MISMATCH_AUDIT_ACTION = 'SUBSCRIPTION_PAYMENT_AMOUNT_MISMATCH'
# Result codes the server sets itself (Daraja's are numeric).
NO_CHECKOUT_ID = 'NO_CHECKOUT_ID'
DUPLICATE_REFERENCE = 'DUPLICATE_REFERENCE'


def pending_for(tenant_id: int) -> Optional[SubscriptionPaymentRequest]:
    return SubscriptionPaymentRequest.query.filter_by(tenant_id=tenant_id, status=PaymentStatus.PENDING).first()


def _locked(request_id: int) -> SubscriptionPaymentRequest:
    return (SubscriptionPaymentRequest.query.filter_by(id=request_id)
            .with_for_update().populate_existing().one())


def _age(request: SubscriptionPaymentRequest, now: datetime) -> timedelta:
    return now - request.created_at


def frozen_quote(request: SubscriptionPaymentRequest) -> Quote:
    """The quote frozen when the request started (a later herd or price change is ignored)."""
    return subscriptions.frozen_quote(price_table_date=request.price_table_date, tier=request.tier,
                                      active_cows=request.active_cows, months=request.months,
                                      amount_kes=request.amount_kes)


def _finish(request: SubscriptionPaymentRequest, status: str, result_code: Optional[str] = None) -> None:
    request.status = status
    request.result_code = result_code if result_code is not None else request.result_code
    request.completed_at = utc_now()


def _credit(request: SubscriptionPaymentRequest, *, receipt: Optional[str], paid_at: datetime) -> None:
    tenant = db.session.get(Tenant, request.tenant_id)
    reference = receipt or request.checkout_request_id
    try:
        entry = record_payment(
            tenant, amount_kes=request.amount_kes, months=request.months, reference=reference, effective_at=paid_at,
            user_id=request.requested_by_user_id, actor={'source': SOURCE, 'payment_request_id': request.id},
            quote=frozen_quote(request),
        )
    except PaymentRefused:
        # The receipt is already in the ledger (recorded by hand with flask subscription record-payment):
        # this farm's entry is the payment; another farm's is a case for a person.
        existing = SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT, reference=reference).first()
        if existing is not None and existing.tenant_id == request.tenant_id and not _linked(existing.id):
            request.ledger_entry_id = existing.id
            _finish(request, PaymentStatus.PAID)
        else:
            _finish(request, PaymentStatus.FAILED, DUPLICATE_REFERENCE)
            log.warning('subscription payment reference already recorded',
                        extra={'event': 'subscription.payment_duplicate_reference', 'payment_id': request.id})
        request.mpesa_receipt = receipt
        return
    request.ledger_entry_id = entry.id
    request.mpesa_receipt = receipt
    _finish(request, PaymentStatus.PAID)


def _linked(entry_id: int) -> bool:
    return db.session.query(SubscriptionPaymentRequest.id).filter_by(ledger_entry_id=entry_id).first() is not None


def _flag_mismatch(request: SubscriptionPaymentRequest, *, paid_amount: Decimal, receipt: Optional[str]) -> None:
    request.paid_amount_kes = paid_amount
    request.mpesa_receipt = receipt
    _finish(request, PaymentStatus.AMOUNT_MISMATCH)
    record_audit(
        user_id=request.requested_by_user_id, action=AMOUNT_MISMATCH_AUDIT_ACTION, entity_type='Tenant',
        entity_id=request.tenant_id, old_value=None, new_value={
            'payment_request_id': request.id, 'amount_kes': str(request.amount_kes),
            'paid_amount_kes': str(paid_amount), 'reference': receipt, 'source': SOURCE,
        }, ip_address=None,
    )
    log.warning('subscription payment amount mismatch',
                extra={'event': 'subscription.payment_amount_mismatch', 'payment_id': request.id})


def settle_paid(request_id: int, *, paid_at: datetime, receipt: Optional[str] = None,
                paid_amount: Optional[Decimal] = None) -> SubscriptionPaymentRequest:
    """Daraja confirmed the payment. ``paid_amount`` (from the callback) must equal the amount
    asked; None (settled by query) means the amount asked, which the STK push fixes. Commits."""
    request = _locked(request_id)
    if request.status == PaymentStatus.PENDING:
        if paid_amount is not None and Decimal(paid_amount) != Decimal(request.amount_kes):
            _flag_mismatch(request, paid_amount=Decimal(paid_amount), receipt=receipt)
        else:
            request.paid_amount_kes = Decimal(request.amount_kes)
            request.paid_at = paid_at
            _credit(request, receipt=receipt, paid_at=paid_at)
            log.info('subscription payment settled', extra={
                'event': 'subscription.payment_settled', 'payment_id': request.id, 'status': request.status})
    db.session.commit()
    return request


def settle_failed(request_id: int, result_code: Optional[str]) -> SubscriptionPaymentRequest:
    request = _locked(request_id)
    if request.status == PaymentStatus.PENDING:
        _finish(request, PaymentStatus.FAILED, result_code)
    db.session.commit()
    return request


def expire(request_id: int) -> SubscriptionPaymentRequest:
    request = _locked(request_id)
    if request.status == PaymentStatus.PENDING:
        _finish(request, PaymentStatus.EXPIRED)
    db.session.commit()
    return request


def query(request: SubscriptionPaymentRequest, *, now: Optional[datetime] = None) -> SubscriptionPaymentRequest:
    """One STK query on a PENDING request, then settle on a definite answer. Daraja unreachable or
    still processing: it stays PENDING (EXPIRED once 24 hours old). A confirmed payment counts from
    the M-Pesa transaction time a success callback reported, otherwise from the request's start,
    and is checked against the amount that callback reported."""
    now = now or utc_now()
    if request.status != PaymentStatus.PENDING:
        return request
    if request.checkout_request_id is None:
        # Daraja never accepted the push (or the server stopped before it heard): nothing to ask.
        return settle_failed(request.id, NO_CHECKOUT_ID) if _age(request, now) >= QUERY_AFTER else request
    request.last_queried_at = now
    db.session.commit()
    try:
        result = daraja_client.stk_query(settings.credentials(), request.checkout_request_id)
    except daraja_client.DarajaError as error:
        log.warning('subscription payment query failed', extra={
            'event': 'subscription.payment_query_failed', 'payment_id': request.id, 'error': type(error).__name__})
        result = None
    if result is not None and result.outcome == QueryOutcome.SUCCESS:
        return settle_paid(request.id, paid_at=request.paid_at or request.created_at,
                           receipt=request.mpesa_receipt, paid_amount=request.paid_amount_kes)
    if result is not None and result.outcome == QueryOutcome.FAILED:
        return settle_failed(request.id, result.result_code)
    if _age(request, now) >= EXPIRE_AFTER:
        return expire(request.id)
    return request


def refresh(request: SubscriptionPaymentRequest, *, throttle: bool = True,
            now: Optional[datetime] = None) -> SubscriptionPaymentRequest:
    """Queries a PENDING request once it is 2 minutes old; with ``throttle``, at most once per 30
    seconds. Anything else is returned unchanged."""
    now = now or utc_now()
    if request.status != PaymentStatus.PENDING or _age(request, now) < QUERY_AFTER:
        return request
    if throttle and request.last_queried_at is not None and now - request.last_queried_at < QUERY_INTERVAL:
        return request
    return query(request, now=now)


def handle_callback(callback: daraja_client.StkCallback) -> None:
    """Safaricom's callback for a push: a hint. Only a PENDING request with that checkout id is
    considered, and only the server's own STK query settles it; anything else changes nothing."""
    request = SubscriptionPaymentRequest.query.filter_by(checkout_request_id=callback.checkout_request_id).first()
    if request is None and callback.succeeded:
        _store_unmatched(callback)
        return
    if request is None or request.status != PaymentStatus.PENDING:
        log.info('subscription payment callback ignored', extra={
            'event': 'subscription.callback_ignored', 'payment_id': request.id if request else None,
            'reason': 'not_pending' if request else 'unmatched'})
        return
    if callback.succeeded:
        _note_success(request.id, callback)
    query(request)


def _note_success(request_id: int, callback: daraja_client.StkCallback) -> None:
    """Keeps what a success callback reported (receipt, amount, transaction time) on the PENDING
    request, so whichever query confirms it (now or later) settles with them."""
    request = _locked(request_id)
    if request.status == PaymentStatus.PENDING and request.mpesa_receipt is None:
        request.mpesa_receipt = callback.receipt
        request.paid_amount_kes = callback.amount
        request.paid_at = callback.transaction_at
    db.session.commit()


def _store_unmatched(callback: daraja_client.StkCallback) -> None:
    """Money no stored request explains: kept once per receipt (masked phone only), never credited."""
    if not callback.receipt:
        log.warning('subscription payment callback unmatched, no receipt',
                    extra={'event': 'subscription.callback_unmatched_no_receipt'})
        return
    db.session.execute(insert(UnmatchedMpesaPayment).values(
        mpesa_receipt=callback.receipt, checkout_request_id=callback.checkout_request_id,
        amount_kes=callback.amount, phone_masked=callback.phone_masked, transaction_at=callback.transaction_at,
        received_at=utc_now(),
    ).on_conflict_do_nothing(index_elements=['mpesa_receipt']))
    db.session.commit()
    log.warning('subscription payment callback unmatched', extra={
        'event': 'subscription.callback_unmatched', 'phone': callback.phone_masked})
