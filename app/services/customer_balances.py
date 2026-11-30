"""What customers owe, summed on the server (BR-002): a credit (a negative balance) is never
subtracted from what the others owe."""
from __future__ import annotations

from decimal import Decimal

from app.utils.numbers import to_decimal

_CENTS = Decimal('0.01')


def owed(balance) -> Decimal:
    """The part of a balance that is owed: the balance when positive, else nothing."""
    return max(to_decimal(balance), Decimal('0'))


def summary(customers) -> dict:
    """The Buyers list's totals over the customers it lists."""
    balances = [customer.account_balance for customer in customers]
    known = [to_decimal(balance) for balance in balances if balance is not None]
    unknown = len(balances) - len(known)
    return {
        'customer_count': len(balances),
        # Null only when a balance is missing (the column is NOT NULL, so not today).
        'total_outstanding_kes': None if unknown else str(sum((owed(b) for b in known), Decimal('0')).quantize(_CENTS)),
        'settled_count': sum(1 for balance in known if balance <= 0),
        'unknown_balance_count': unknown,
    }
