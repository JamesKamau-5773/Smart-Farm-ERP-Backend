"""How an adjustment of a buyer's balance is shown: its words and its amount with a sign."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from sqlalchemy import case

from app.models.finance import AdjustmentReason, Transaction, TransactionType
from app.utils.user_display import display_name

_LABELS = {
    AdjustmentReason.OPENING_BALANCE: 'Opening balance',
    AdjustmentReason.PAYMENT_ENTERED_WRONGLY: 'Payment entered wrongly',
    AdjustmentReason.OTHER: 'Other',
}


def describe(reason: str, note: Optional[str]) -> str:
    text = f'Balance adjustment: {_LABELS[AdjustmentReason(reason)]}'
    return f'{text} – {note}' if note else text


def signed_amount_sql():
    """What an adjustment added to the balance; negative when it lowered it."""
    return case((Transaction.transaction_type == TransactionType.CREDIT, -Transaction.amount), else_=Transaction.amount)


def serialize(entry: Transaction) -> Optional[dict]:
    """Why, how much and by whom; None for an entry that is not an adjustment."""
    if entry.adjustment_reason is None:
        return None
    amount = Decimal(entry.amount)
    return {
        'reason': entry.adjustment_reason,
        'note': entry.adjustment_note,
        'amount': float(-amount if entry.transaction_type == TransactionType.CREDIT else amount),
        'recorded_by': {'id': entry.recorded_by, 'name': display_name(entry.recorded_by)},
    }
