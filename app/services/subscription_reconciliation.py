"""``flask subscription reconcile``: settles stuck payments, for a 5-minute cron (Render).

Every PENDING request at least 2 minutes old gets one STK query (settled on a definite answer,
EXPIRED once 24 hours old without one). AMOUNT_MISMATCH requests (counts and farm codes) and
unmatched M-Pesa payments (counts and receipts) are listed for settlement by hand, never a phone.
With ``apply=False`` (--dry-run) nothing is queried or changed.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from app import db
from app.models.subscription import (
    LedgerKind, PaymentStatus, SubscriptionLedgerEntry, SubscriptionPaymentRequest, UnmatchedMpesaPayment,
)
from app.models.tenant import Tenant
from app.services import subscription_mpesa_settings as settings
from app.services import subscription_settlement as settlement
from app.utils.clock import utc_now

log = logging.getLogger(__name__)


class ReconcileRefused(Exception):
    pass


@dataclass
class Reconciliation:
    pending: int = 0              # PENDING requests found
    due: int = 0                  # ... old enough to query
    past_expiry: int = 0          # ... of which 24 hours old (EXPIRED unless the query answers)
    outcomes: dict = field(default_factory=dict)   # status after the query -> count
    errors: int = 0
    mismatch_farm_codes: List[str] = field(default_factory=list)   # one per AMOUNT_MISMATCH request
    unmatched_receipts: List[str] = field(default_factory=list)    # unmatched payments not yet settled


def amount_mismatches(tenant_id: Optional[int] = None) -> List[SubscriptionPaymentRequest]:
    query = SubscriptionPaymentRequest.query.filter_by(status=PaymentStatus.AMOUNT_MISMATCH)
    if tenant_id is not None:
        query = query.filter_by(tenant_id=tenant_id)
    return query.order_by(SubscriptionPaymentRequest.id).all()


def unmatched_payments() -> List[UnmatchedMpesaPayment]:
    """Unmatched M-Pesa payments not yet settled by hand: settled once their receipt is the
    reference of a ledger PAYMENT (record-payment) or REFUND_NOTE (refund-note)."""
    settled = db.session.query(SubscriptionLedgerEntry.reference).filter(
        SubscriptionLedgerEntry.kind.in_((LedgerKind.PAYMENT, LedgerKind.REFUND_NOTE)),
        SubscriptionLedgerEntry.reference == UnmatchedMpesaPayment.mpesa_receipt,
    ).exists()
    return UnmatchedMpesaPayment.query.filter(~settled).order_by(UnmatchedMpesaPayment.id).all()


def unmatched_line(receipts: List[str]) -> str:
    """The one wording of the unmatched list (reconcile and status): count and receipts, no phones."""
    return (f'unmatched M-Pesa payments to settle by hand: {len(receipts)}'
            f'{" (" + ", ".join(receipts) + ")" if receipts else ""}')


def _farm_codes(requests) -> List[str]:
    codes = dict(db.session.query(Tenant.id, Tenant.farm_code).filter(
        Tenant.id.in_({request.tenant_id for request in requests})).all()) if requests else {}
    return [codes[request.tenant_id] for request in requests]


def reconcile(*, apply: bool, now: Optional[datetime] = None) -> Reconciliation:
    now = now or utc_now()
    pending = SubscriptionPaymentRequest.query.filter_by(status=PaymentStatus.PENDING).order_by(
        SubscriptionPaymentRequest.id).all()
    due = [request for request in pending if now - request.created_at >= settlement.QUERY_AFTER]
    result = Reconciliation(pending=len(pending), due=len(due),
                            past_expiry=sum(now - request.created_at >= settlement.EXPIRE_AFTER for request in due))
    if apply and due:
        if not settings.is_configured():
            raise ReconcileRefused('M-Pesa is not configured (SUBSCRIPTION_MPESA_*): nothing was queried.')
        for request in due:
            try:
                status = settlement.query(request, now=now).status
            except Exception:
                db.session.rollback()
                result.errors += 1
                log.exception('subscription payment reconcile failed', extra={
                    'event': 'subscription.reconcile_failed', 'payment_id': request.id})
                continue
            result.outcomes[status] = result.outcomes.get(status, 0) + 1
    result.mismatch_farm_codes = _farm_codes(amount_mismatches())
    result.unmatched_receipts = [payment.mpesa_receipt for payment in unmatched_payments()]
    return result


def report_lines(result: Reconciliation, *, apply: bool) -> List[str]:
    lines = [f'Reconcile subscription payments{"" if apply else " (dry run: nothing queried or changed)"}',
             f'pending: {result.pending} ({result.due} due a query, {result.past_expiry} past 24 hours)']
    if apply:
        settled = ', '.join(f'{status} {count}' for status, count in sorted(result.outcomes.items())) or 'none'
        lines.append(f'queried: {sum(result.outcomes.values())} -> {settled}; errors: {result.errors}')
    codes = sorted(set(result.mismatch_farm_codes))
    lines.append(f'amount mismatches to settle by hand: {len(result.mismatch_farm_codes)}'
                 f'{" (" + ", ".join(codes) + ")" if codes else ""}')
    lines.append(unmatched_line(result.unmatched_receipts))
    return lines
