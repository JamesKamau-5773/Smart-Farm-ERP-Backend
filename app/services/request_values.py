"""Reading what a request sends: days, ids and amounts, each refused with a reason code. Saves nothing."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_today
from app.utils.datetimes import parse_iso_date

CENT = Decimal('0.01')
TOO_LARGE = Decimal(10) ** 8  # litres and money are stored with 8 digits before the point
MAX_ID = 2 ** 31 - 1


class ValueRefused(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def parse_day(raw, *, future_allowed: bool = False) -> date:
    """A farm day, one that has come unless ``future_allowed``. Raises ValueRefused with the reason."""
    if raw in (None, ''):
        raise ValueRefused('required')
    try:
        day = parse_iso_date(raw)
    except ValueError:
        raise ValueRefused('invalid')
    if day > farm_today() and not future_allowed:
        raise ValueRefused('in_future')
    return day


def parse_day_or_refuse(raw, field_name: str, *, future_allowed: bool = False) -> date:
    kind = 'a day' if future_allowed else 'a past or present day'
    return _or_refuse(lambda: parse_day(raw, future_allowed=future_allowed), field_name, f'{kind}, as YYYY-MM-DD')


def parse_id_or_refuse(raw, field_name: str) -> int:
    return _or_refuse(lambda: parse_id(raw), field_name, "one of the farm's buyers")


def parse_liters_or_refuse(raw, field_name: str, *, at_most: Optional[Decimal] = None) -> Decimal:
    """Litres to deliver; with ``at_most``, a part of them, which may be 0."""
    if at_most is None:
        return _or_refuse(lambda: parse_positive(raw), field_name, 'a number above 0 with at most 2 decimals')
    return _or_refuse(lambda: _parse_part(raw, at_most), field_name,
                      'a number from 0 to the litres delivered, with at most 2 decimals')


def _or_refuse(parse, field_name: str, expected: str):
    try:
        return parse()
    except ValueRefused as error:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f'{field_name} must be {expected}.', 400,
                       fields={field_name: error.reason})


def parse_id(raw) -> int:
    if raw in (None, ''):
        raise ValueRefused('required')
    if isinstance(raw, bool) or not (isinstance(raw, int) or (isinstance(raw, str) and raw.strip().isdecimal())):
        raise ValueRefused('invalid')
    customer_id = int(raw)
    if not 0 < customer_id <= MAX_ID:
        raise ValueRefused('not_found')
    return customer_id


def _parse_part(raw, whole: Decimal) -> Decimal:
    try:
        part = parse_positive(raw)
    except ValueRefused as error:
        if error.reason != 'must_be_positive':
            raise
        if Decimal(str(raw)) < 0:
            raise ValueRefused('invalid')
        return Decimal('0')
    if part > whole:
        raise ValueRefused('too_large')
    return part


def parse_positive(raw) -> Decimal:
    """Litres or money above 0, as they can be stored."""
    number = _parse_number(raw)
    if number <= 0:
        raise ValueRefused('must_be_positive')
    return _storable(number)


def parse_up_or_down(raw) -> Decimal:
    """An amount to add, or to take away when negative. Adding 0 is no change, so it is refused."""
    number = _parse_number(raw)
    if number == 0:
        raise ValueRefused('invalid')
    return _storable(number)


def _parse_number(raw) -> Decimal:
    if raw in (None, ''):
        raise ValueRefused('required')
    if isinstance(raw, bool):
        raise ValueRefused('invalid')
    try:
        number = Decimal(str(raw))
    except InvalidOperation:
        raise ValueRefused('invalid')
    if not number.is_finite():
        raise ValueRefused('invalid')
    return number


def _storable(number: Decimal) -> Decimal:
    if abs(number) >= TOO_LARGE:
        raise ValueRefused('too_large')
    if number != number.quantize(CENT):
        raise ValueRefused('too_many_decimals')
    return number
