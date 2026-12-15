"""Recording a subscription payment: the one path by which money extends a farm's subscription.

``record_payment`` refuses a reference already recorded and an amount below the quote, writes the
ledger PAYMENT entry and its audit row, and flushes; the caller commits (the CLI after its
preview, the M-Pesa callback inside its locked transaction). How far the payment extends the
period is not decided here: the timeline derives it from the entry's ``effective_at``
(app/services/subscription_status.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.tenant import Tenant
from app.services import subscription_service as subscriptions
from app.services.audit_service import record_audit
from app.utils.clock import farm_day_bounds, farm_today, to_farm_date, utc_now

AUDIT_ACTIONS = {
    LedgerKind.PAYMENT: 'SUBSCRIPTION_PAYMENT_RECORDED',
    LedgerKind.COMP: 'SUBSCRIPTION_COMP_GRANTED',
    LedgerKind.REVOCATION: 'SUBSCRIPTION_ENTRY_REVOKED',
    LedgerKind.REFUND_NOTE: 'SUBSCRIPTION_REFUND_NOTED',
}


class PaymentRefused(ValueError):
    """``reason``: DUPLICATE_REFERENCE or BELOW_QUOTE; the message is for the operator."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class PreparedPayment:
    entry: SubscriptionLedgerEntry      # not yet added to the session
    quote: subscriptions.Quote

    @property
    def credit_kes(self) -> Decimal:
        return Decimal(self.entry.amount_kes) - self.quote.amount_kes


def kes(amount) -> str:
    return f'KES {Decimal(amount):,.0f}'


def effective_at_for(paid_on: Optional[date]) -> datetime:
    """When a payment made outside the app counts from: today's from now, an earlier farm day's
    from that day's start."""
    if paid_on is None or paid_on == farm_today():
        return utc_now()
    return farm_day_bounds(paid_on)[0]


def reference_taken(reference: str) -> bool:
    """Receipt codes are unique across every farm (a unique index enforces it too)."""
    return db.session.query(SubscriptionLedgerEntry.id).filter_by(
        kind=LedgerKind.PAYMENT, reference=reference).first() is not None


def prepare_payment(tenant: Tenant, *, amount_kes, months: int, reference: str, effective_at: datetime,
                    quote: Optional[subscriptions.Quote] = None) -> PreparedPayment:
    """The PAYMENT entry ``record_payment`` would write, or ``PaymentRefused``. ``quote`` defaults
    to the farm's quote on the payment's farm day; an STK payment passes the one frozen at start."""
    if reference_taken(reference):
        raise PaymentRefused('DUPLICATE_REFERENCE', f'A payment with reference {reference} is already recorded.')
    quote = quote or subscriptions.quote(tenant, months, day=to_farm_date(effective_at))
    amount = Decimal(amount_kes)
    if amount < quote.amount_kes:
        raise PaymentRefused('BELOW_QUOTE', f'{kes(amount)} is less than the quote, {kes(quote.amount_kes)}.')
    entry = SubscriptionLedgerEntry(
        tenant_id=tenant.id, kind=LedgerKind.PAYMENT, months=months, amount_kes=amount,
        quoted_amount_kes=quote.amount_kes, tier=quote.tier.name, active_cows=quote.active_cows,
        price_table_date=quote.table.effective_from, reference=reference, effective_at=effective_at,
    )
    return PreparedPayment(entry=entry, quote=quote)


def audit_ledger_entry(entry: SubscriptionLedgerEntry, *, user_id: Optional[int], actor: dict) -> None:
    """The audit row every ledger write carries: ids, amounts, the reference and the reason; no
    personal data. ``actor`` says who or what wrote it."""
    record_audit(
        user_id=user_id, action=AUDIT_ACTIONS[entry.kind], entity_type='Tenant', entity_id=entry.tenant_id,
        old_value=None, new_value={
            'entry_id': entry.id, 'kind': entry.kind, 'months': entry.months, 'days': entry.days,
            'amount_kes': str(entry.amount_kes) if entry.amount_kes is not None else None,
            'quoted_amount_kes': str(entry.quoted_amount_kes) if entry.quoted_amount_kes is not None else None,
            'tier': entry.tier, 'reference': entry.reference, 'revokes_entry_id': entry.revokes_entry_id,
            'reason': entry.reason, **actor,
        }, ip_address=None,
    )


def add_entry(entry: SubscriptionLedgerEntry, *, user_id: Optional[int], actor: dict) -> SubscriptionLedgerEntry:
    db.session.add(entry)
    db.session.flush()
    audit_ledger_entry(entry, user_id=user_id, actor=actor)
    return entry


def record_payment(tenant: Tenant, *, amount_kes, months: int, reference: str, effective_at: datetime,
                   user_id: Optional[int], actor: dict,
                   quote: Optional[subscriptions.Quote] = None) -> SubscriptionLedgerEntry:
    """Writes the PAYMENT entry and its audit row (flushed, not committed), or ``PaymentRefused``."""
    prepared = prepare_payment(tenant, amount_kes=amount_kes, months=months, reference=reference,
                               effective_at=effective_at, quote=quote)
    return add_entry(prepared.entry, user_id=user_id, actor=actor)
