"""Safaricom Daraja (M-Pesa) over HTTP: the one module that talks to Safaricom.

It knows the wire format only: the OAuth token, the STK password, the STK push and the STK
query. Who pays for what, and what a result means for a farm, is decided by the callers. The
credentials are always a parameter (subscriptions and the paused customer payments have their
own), so nothing here reads the app config. Every call has a timeout. Nothing is logged: the
callers log what they need, with the phone masked.

Errors: ``DarajaUnavailable`` (no answer: network, timeout, failed token) and ``DarajaRejected``
(Daraja answered with an error; ``code`` is its ``errorCode`` or ``ResponseCode``).
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

import requests
from requests.auth import HTTPBasicAuth

from app.utils.clock import farm_now, farm_timezone, from_farm_wall_clock
from app.utils.masking import mask_phone

BASE_URLS = {
    'production': 'https://api.safaricom.co.ke',
    'sandbox': 'https://sandbox.safaricom.co.ke',
}
# (connect, read) seconds. Daraja answers an STK push in a few seconds when it is healthy.
TIMEOUT = (5, 20)

PAYBILL = 'CustomerPayBillOnline'
BUY_GOODS = 'CustomerBuyGoodsOnline'

# STK query: Daraja's answers while the customer has not finished (an HTTP 500 with this error
# code, or this ResultCode).
STILL_PROCESSING = '500.001.1001'
STILL_PROCESSING_RESULT_CODES = frozenset({'4999'})
# STK push: Daraja's answer when the phone number is not one it can prompt (e.g. not Safaricom).
INVALID_PHONE = '400.002.02'

ACCOUNT_REFERENCE_MAX = 12
DESCRIPTION_MAX = 13


class DarajaError(Exception):
    """Base for every Daraja failure."""


class DarajaUnavailable(DarajaError):
    """No usable answer: network error, timeout, or no token."""


class DarajaRejected(DarajaError):
    """Daraja answered with an error."""

    def __init__(self, code: Optional[str], message: str = '', http_status: Optional[int] = None):
        super().__init__(f'Daraja rejected the request ({code})')
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True)
class DarajaCredentials:
    consumer_key: str
    consumer_secret: str
    shortcode: str            # BusinessShortCode: the paybill, or the Buy Goods store (head office) number
    passkey: str
    environment: str = 'sandbox'
    till_number: Optional[str] = None   # set: Buy Goods (the till receives the money)

    @property
    def base_url(self) -> str:
        return base_url(self.environment)

    @property
    def transaction_type(self) -> str:
        return BUY_GOODS if self.till_number else PAYBILL

    @property
    def party_b(self) -> str:
        return str(self.till_number or self.shortcode)


@dataclass(frozen=True)
class StkPushAccepted:
    merchant_request_id: Optional[str]
    checkout_request_id: str
    customer_message: Optional[str] = None


class QueryOutcome:
    SUCCESS = 'SUCCESS'
    FAILED = 'FAILED'
    PENDING = 'PENDING'


@dataclass(frozen=True)
class StkQueryResult:
    outcome: str                      # QueryOutcome
    result_code: Optional[str] = None
    result_desc: Optional[str] = None


def base_url(environment: Optional[str]) -> str:
    return BASE_URLS['production'] if environment == 'production' else BASE_URLS['sandbox']


def timestamp(now: Optional[datetime] = None) -> str:
    """Daraja's timestamp: the Nairobi wall clock (the farm clock), YYYYMMDDHHMMSS."""
    return (now.astimezone(farm_timezone()) if now else farm_now()).strftime('%Y%m%d%H%M%S')


def stk_password(shortcode: str, passkey: str, stamp: str) -> str:
    """Base64(shortcode + passkey + timestamp), as Daraja requires."""
    return base64.b64encode(f'{shortcode}{passkey}{stamp}'.encode('utf-8')).decode('utf-8')


def access_token(credentials: DarajaCredentials, *, timeout=TIMEOUT) -> Optional[str]:
    if not credentials.consumer_key or not credentials.consumer_secret:
        raise DarajaUnavailable('Daraja consumer key/secret not configured')
    try:
        response = requests.get(
            f'{credentials.base_url}/oauth/v1/generate?grant_type=client_credentials',
            auth=HTTPBasicAuth(credentials.consumer_key, credentials.consumer_secret),
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json().get('access_token')
    except (requests.exceptions.RequestException, ValueError) as error:
        raise DarajaUnavailable('Daraja token request failed') from error


def _post(credentials: DarajaCredentials, path: str, payload: dict, *, timeout) -> requests.Response:
    token = access_token(credentials, timeout=timeout)
    try:
        return requests.post(f'{credentials.base_url}{path}', json=payload, timeout=timeout,
                             headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    except requests.exceptions.RequestException as error:
        raise DarajaUnavailable(f'Daraja request to {path} failed') from error


def _json(response: requests.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {}


def _rejection(response: requests.Response, body: dict) -> DarajaRejected:
    code = body.get('errorCode') or body.get('ResponseCode')
    return DarajaRejected(str(code) if code is not None else None,
                          str(body.get('errorMessage') or body.get('ResponseDescription') or ''),
                          http_status=response.status_code)


def _signed(credentials: DarajaCredentials, now: Optional[datetime]) -> dict:
    stamp = timestamp(now)
    return {
        'BusinessShortCode': str(credentials.shortcode),
        'Password': stk_password(str(credentials.shortcode), str(credentials.passkey), stamp),
        'Timestamp': stamp,
    }


def stk_push(credentials: DarajaCredentials, *, phone: str, amount: int, account_reference: str,
             description: str, callback_url: str, now: Optional[datetime] = None,
             timeout=TIMEOUT) -> StkPushAccepted:
    """Prompts ``phone`` (2547XXXXXXXX / 2541XXXXXXXX: digits, country code, no '+') to pay
    ``amount`` whole KES. Returns Daraja's ids when it accepted the request."""
    payload = {
        **_signed(credentials, now),
        'TransactionType': credentials.transaction_type,
        'Amount': int(amount),
        'PartyA': phone,
        'PartyB': credentials.party_b,
        'PhoneNumber': phone,
        'CallBackURL': callback_url,
        'AccountReference': account_reference[:ACCOUNT_REFERENCE_MAX],
        'TransactionDesc': description[:DESCRIPTION_MAX],
    }
    response = _post(credentials, '/mpesa/stkpush/v1/processrequest', payload, timeout=timeout)
    body = _json(response)
    code = body.get('ResponseCode')
    if response.status_code == 200 and str(code) == '0' and body.get('CheckoutRequestID'):
        return StkPushAccepted(merchant_request_id=body.get('MerchantRequestID'),
                               checkout_request_id=body['CheckoutRequestID'],
                               customer_message=body.get('CustomerMessage'))
    raise _rejection(response, body)


def stk_query(credentials: DarajaCredentials, checkout_request_id: str, *, now: Optional[datetime] = None,
              timeout=TIMEOUT) -> StkQueryResult:
    """What became of an STK push: SUCCESS (ResultCode 0), FAILED (any other ResultCode: cancelled,
    timed out on the phone, insufficient funds...) or PENDING (the customer has not finished)."""
    payload = {**_signed(credentials, now), 'CheckoutRequestID': checkout_request_id}
    response = _post(credentials, '/mpesa/stkpushquery/v1/query', payload, timeout=timeout)
    body = _json(response)
    if body.get('errorCode') == STILL_PROCESSING:
        return StkQueryResult(QueryOutcome.PENDING, None, body.get('errorMessage'))
    result_code = body.get('ResultCode')
    if response.status_code == 200 and result_code is not None:
        result_code = str(result_code)
        if result_code in STILL_PROCESSING_RESULT_CODES:
            return StkQueryResult(QueryOutcome.PENDING, result_code, body.get('ResultDesc'))
        outcome = QueryOutcome.SUCCESS if result_code == '0' else QueryOutcome.FAILED
        return StkQueryResult(outcome, result_code, body.get('ResultDesc'))
    raise _rejection(response, body)


@dataclass(frozen=True)
class StkCallback:
    """What Safaricom's STK callback says. The payer's phone is kept only masked."""
    checkout_request_id: Optional[str]
    result_code: Optional[str]
    amount: Optional[Decimal] = None
    receipt: Optional[str] = None
    transaction_at: Optional[datetime] = None   # UTC
    phone_masked: Optional[str] = None

    @property
    def succeeded(self) -> bool:
        return self.result_code == '0'


def transaction_time(value) -> Optional[datetime]:
    """The callback's TransactionDate (YYYYMMDDHHMMSS, Nairobi time) as a UTC instant."""
    try:
        return from_farm_wall_clock(datetime.strptime(str(value), '%Y%m%d%H%M%S'))
    except (TypeError, ValueError):
        return None


def parse_stk_callback(body) -> Optional[StkCallback]:
    """The STK callback body, or None when it is not one."""
    root = body.get('Body') if isinstance(body, dict) else None
    callback = root.get('stkCallback') if isinstance(root, dict) else None
    if not isinstance(callback, dict) or not callback.get('CheckoutRequestID'):
        return None
    items = (callback.get('CallbackMetadata') or {}).get('Item') or []
    values = {item.get('Name'): item.get('Value') for item in items if isinstance(item, dict)}
    try:
        amount = Decimal(str(values['Amount'])) if values.get('Amount') is not None else None
    except (InvalidOperation, ValueError):
        amount = None
    result_code = callback.get('ResultCode')
    return StkCallback(
        checkout_request_id=str(callback['CheckoutRequestID']),
        result_code=str(result_code) if result_code is not None else None,
        amount=amount,
        receipt=str(values['MpesaReceiptNumber']) if values.get('MpesaReceiptNumber') else None,
        transaction_at=transaction_time(values.get('TransactionDate')),
        phone_masked=mask_phone(values.get('PhoneNumber')) or None,
    )
