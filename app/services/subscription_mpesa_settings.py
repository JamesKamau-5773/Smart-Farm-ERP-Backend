"""The SUBSCRIPTION_MPESA_* settings (config.py), read in one place.

Buy Goods or paybill is chosen by config only: SUBSCRIPTION_MPESA_TILL_NUMBER set means Buy
Goods. Any required value missing: ``MPESA_NOT_CONFIGURED`` (503). The callback token is a
secret: it is never logged or returned.
"""
from __future__ import annotations

from typing import Tuple

from flask import current_app

from app.services.daraja_client import DarajaCredentials
from app.utils.api_errors import ApiError, ErrorCode

CALLBACK_PATH = '/api/subscription/mpesa/callback/'
_REQUIRED = (
    'SUBSCRIPTION_MPESA_CONSUMER_KEY', 'SUBSCRIPTION_MPESA_CONSUMER_SECRET', 'SUBSCRIPTION_MPESA_SHORTCODE',
    'SUBSCRIPTION_MPESA_PASSKEY', 'SUBSCRIPTION_MPESA_CALLBACK_BASE_URL', 'SUBSCRIPTION_MPESA_CALLBACK_TOKEN',
)


def _value(name: str) -> str:
    return str(current_app.config.get(name) or '').strip()


def is_configured() -> bool:
    return all(_value(name) for name in _REQUIRED)


def require_configured() -> None:
    if not is_configured():
        raise ApiError(ErrorCode.MPESA_NOT_CONFIGURED, 'M-Pesa payments are not configured on this server.', 503)


def credentials() -> DarajaCredentials:
    require_configured()
    return DarajaCredentials(
        consumer_key=_value('SUBSCRIPTION_MPESA_CONSUMER_KEY'),
        consumer_secret=_value('SUBSCRIPTION_MPESA_CONSUMER_SECRET'),
        shortcode=_value('SUBSCRIPTION_MPESA_SHORTCODE'),
        passkey=_value('SUBSCRIPTION_MPESA_PASSKEY'),
        environment=_value('SUBSCRIPTION_MPESA_ENVIRONMENT') or 'sandbox',
        till_number=_value('SUBSCRIPTION_MPESA_TILL_NUMBER') or None,
    )


def callback_token() -> str:
    return _value('SUBSCRIPTION_MPESA_CALLBACK_TOKEN')


def callback_url() -> str:
    return f"{_value('SUBSCRIPTION_MPESA_CALLBACK_BASE_URL').rstrip('/')}{CALLBACK_PATH}{callback_token()}"


def callback_allowed_ips() -> Tuple[str, ...]:
    """Empty: the IP allowlist is off (the default)."""
    return tuple(current_app.config.get('SUBSCRIPTION_MPESA_CALLBACK_ALLOWED_IPS') or ())
