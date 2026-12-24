"""What a buyer (customer) create or edit may say. Saves nothing."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.models.finance import Customer
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.text import looks_like_email, optional_text

DETAIL_FIELDS = ('contact_person', 'email', 'address', 'customer_type')


def parse_details(data: dict) -> dict:
    """The contact details that were sent, as they are saved: trimmed, and None when left blank."""
    details = {field: _parse_detail(field, data[field]) for field in DETAIL_FIELDS if field in data}
    if details.get('email') and not looks_like_email(details['email']):
        raise _refused('email', 'invalid', 'email must be a valid email address.')
    return details


def refuse_balance(data: dict, current) -> None:
    """A balance changes only through deliveries, payments and balance adjustments (BalanceAdjustmentService). Sending back the one the buyer already
    has (0 for a new buyer) sets nothing, so it is let through: the app's form does so on every save."""
    sent = data.get('account_balance')
    if sent in (None, '') or _is_amount(sent, Decimal(current or 0)):
        return
    raise _refused('account_balance', 'read_only', "A buyer's balance cannot be set here. It changes only "
                                                   'through deliveries, payments and balance adjustments.')


def _parse_detail(field: str, value):
    if value is not None and not isinstance(value, str):
        raise _refused(field, 'invalid', f'{field} must be text.')
    text = optional_text(value)
    limit = getattr(Customer, field).type.length
    if text is not None and len(text) > limit:
        raise _refused(field, 'too_long', f'{field} must be at most {limit} characters.')
    return text


def _is_amount(value, amount: Decimal) -> bool:
    try:
        return not isinstance(value, bool) and Decimal(str(value)) == amount
    except InvalidOperation:
        return False


def _refused(field: str, reason: str, message: str) -> ApiError:
    return ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields={field: reason})
