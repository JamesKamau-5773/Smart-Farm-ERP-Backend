"""The SUBSCRIPTION_MANUAL_MPESA_* settings (config.py), read in one place: where a farm sends
its subscription money when it pays by M-Pesa outside the app.

One way to pay is shown: a paybill (with the farm code as the account number), else a Buy Goods
till, else a phone number for Send Money. None set: ``MANUAL_PAYMENT_NOT_CONFIGURED`` (503). The
number is never written in code: it comes from the server's environment.
"""
from __future__ import annotations

from typing import Optional

from flask import current_app

from app.utils.api_errors import ApiError, ErrorCode

PAYBILL = 'PAYBILL'
TILL = 'TILL'
SEND_MONEY = 'SEND_MONEY'


def _value(name: str) -> Optional[str]:
    return str(current_app.config.get(name) or '').strip() or None


def is_configured() -> bool:
    return instructions_for(None) is not None


def instructions_for(farm_code: Optional[str]) -> Optional[dict]:
    """Where to send the money, or None when nothing is set."""
    name = _value('SUBSCRIPTION_MANUAL_MPESA_NAME')
    paybill = _value('SUBSCRIPTION_MANUAL_MPESA_PAYBILL')
    if paybill:
        return {'method': PAYBILL, 'number': paybill, 'account_number': farm_code, 'name': name}
    till = _value('SUBSCRIPTION_MANUAL_MPESA_TILL')
    if till:
        return {'method': TILL, 'number': till, 'account_number': None, 'name': name}
    phone = _value('SUBSCRIPTION_MANUAL_MPESA_PHONE')
    if phone:
        return {'method': SEND_MONEY, 'number': phone, 'account_number': None, 'name': name}
    return None


def require_instructions(farm_code: Optional[str]) -> dict:
    instructions = instructions_for(farm_code)
    if instructions is None:
        raise ApiError(ErrorCode.MANUAL_PAYMENT_NOT_CONFIGURED,
                       'Paying by M-Pesa outside the app is not set up on this server.', 503)
    return instructions
