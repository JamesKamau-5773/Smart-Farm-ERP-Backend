"""What a request to adjust a buyer's balance says, and everything that is wrong with it. Saves nothing."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from app.models.finance import AdjustmentReason, Transaction
from app.services.request_values import ValueRefused, parse_day, parse_positive, parse_up_or_down
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.text import optional_text

MAX_NOTE = Transaction.__table__.c.adjustment_note.type.length
# Kept on older adjustments, which still read; a payment entered wrongly is now corrected on the payment itself.
RETIRED_REASONS = frozenset({AdjustmentReason.PAYMENT_ENTERED_WRONGLY})
USE_PAYMENT_CORRECTION = 'use_payment_correction'
DIRECTIONS = {'more': Decimal(1), 'less': Decimal(-1)}  # the buyer owes more, or less


@dataclass(frozen=True)
class BalanceAdjustment:
    amount: Decimal  # what the buyer owes more, or less when negative
    day: date
    reason: AdjustmentReason
    note: Optional[str]

    @classmethod
    def parse(cls, data) -> 'BalanceAdjustment':
        data = data if isinstance(data, dict) else {}
        values, refused = {}, {}
        _parse_change(data, values, refused)
        for field, parse in (('date', parse_day), ('reason', _parse_reason), ('note', _parse_note)):
            try:
                values[field] = parse(data.get(field))
            except ValueRefused as error:
                refused[field] = error.reason
        if values.get('reason') is AdjustmentReason.OTHER and 'note' not in refused and not values['note']:
            refused['note'] = 'required'
        if refused:
            raise refusal(refused)
        return cls(values['amount'], values['date'], values['reason'], values['note'])


def parse_change(data) -> Decimal:
    """Only the change of the balance (``amount``, ``direction``), as saving reads it: for a preview."""
    values, refused = {}, {}
    _parse_change(data if isinstance(data, dict) else {}, values, refused)
    if refused:
        raise refusal(refused)
    return values['amount']


def _parse_change(data: dict, values: dict, refused: dict) -> None:
    """``amount`` signed (more owed, or less when negative); or ``amount`` above 0 with ``direction`` ``more``/``less``."""
    raw_direction = data.get('direction')
    if raw_direction in (None, ''):
        parse = parse_up_or_down
    elif raw_direction in DIRECTIONS:
        sign = DIRECTIONS[raw_direction]
        parse = lambda raw: sign * parse_positive(raw)  # noqa: E731
    else:
        refused['direction'] = 'invalid'
        return
    try:
        values['amount'] = parse(data.get('amount'))
    except ValueRefused as error:
        refused['amount'] = error.reason


def refusal(fields: dict) -> ApiError:
    message = f"The balance was not changed. Correct: {', '.join(fields)}."
    if fields.get('reason') == USE_PAYMENT_CORRECTION:
        message += (' A payment entered wrongly is corrected on the payment itself: '
                    'POST /api/finance/transactions/<id>/corrections, or /cancel when it never happened.')
    return ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields=fields)


def _parse_reason(raw) -> AdjustmentReason:
    if raw in (None, ''):
        raise ValueRefused('required')
    try:
        reason = AdjustmentReason(raw)
    except ValueError:
        raise ValueRefused('invalid')
    if reason in RETIRED_REASONS:
        raise ValueRefused(USE_PAYMENT_CORRECTION)
    return reason


def _parse_note(raw) -> Optional[str]:
    if raw is not None and not isinstance(raw, str):
        raise ValueRefused('invalid')
    note = optional_text(raw)
    if note and len(note) > MAX_NOTE:
        raise ValueRefused('too_long')
    return note
