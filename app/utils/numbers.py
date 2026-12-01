"""Number parsing shared by services and repositories."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional

ZERO = Decimal('0')


def to_decimal(value, *, default: Optional[Decimal] = None) -> Decimal:
    """``value`` as a Decimal; ``None`` is 0.

    A value that is not a number raises ``decimal.InvalidOperation``, unless ``default`` is given,
    in which case that is returned instead (for tolerant readers of stored or reference data).
    """
    if isinstance(value, Decimal):
        return value
    if value is None:
        return ZERO
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        if default is None:
            raise
        return default
