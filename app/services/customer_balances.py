"""What customers owe, summed on the server (BR-002): a credit (a negative balance) is never
subtracted from what the others owe, and an archived customer's debt is never left out."""
from __future__ import annotations

from decimal import Decimal

from app.services.customer_archive_service import CustomerArchive
from app.utils.numbers import to_decimal

_CENTS = Decimal('0.01')


def owed(balance) -> Decimal:
    """The part of a balance that is owed: the balance when positive, else nothing."""
    return max(to_decimal(balance), Decimal('0'))


def total_owed(customers):
    """What the customers owe together, as text with cents, or None when a balance is missing."""
    balances = [customer.account_balance for customer in customers]
    if any(balance is None for balance in balances):  # the column is NOT NULL, so not today
        return None
    return str(sum((owed(balance) for balance in balances), Decimal('0')).quantize(_CENTS))


def summary(customers, farm_customers) -> dict:
    """The Buyers list's totals. The counts are over the ``customers`` it lists; what is owed is over every one of the
    farm's ``farm_customers``, archived ones included, whatever the list's status filter."""
    known = [to_decimal(customer.account_balance) for customer in customers if customer.account_balance is not None]
    return {
        'customer_count': len(customers),
        'total_outstanding_kes': total_owed(farm_customers),
        'archived_outstanding_kes': total_owed(c for c in farm_customers if CustomerArchive.is_archived(c)),
        'settled_count': sum(1 for balance in known if balance <= 0),
        'unknown_balance_count': len(customers) - len(known),
    }
