"""app/services/daraja_client.py: the Daraja wire format, with every HTTP call mocked."""
import base64
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.services import daraja_client as daraja
from app.utils.clock import farm_timezone
from app.services.daraja_client import DarajaCredentials, DarajaRejected, DarajaUnavailable, QueryOutcome

PAYBILL = DarajaCredentials(consumer_key='key', consumer_secret='secret', shortcode='174379', passkey='pk')
TILL = DarajaCredentials(consumer_key='key', consumer_secret='secret', shortcode='174379', passkey='pk',
                         environment='production', till_number='5551234')
# 09:30:15 UTC is 12:30:15 in Nairobi.
NOW = datetime(2026, 3, 1, 9, 30, 15, tzinfo=timezone.utc)


def _response(status, body):
    response = MagicMock(status_code=status)
    response.json.return_value = body
    if status >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(response=response)
    return response


def _token():
    return patch('requests.get', return_value=_response(200, {'access_token': 'tok', 'expires_in': '3599'}))


def _push(credentials=PAYBILL, **overrides):
    arguments = dict(phone='254712345678', amount=1500, account_reference='MS-0012',
                     description='Subscription', callback_url='https://api.example.test/cb/x', now=NOW)
    return daraja.stk_push(credentials, **{**arguments, **overrides})


def test_password_and_timestamp_use_the_nairobi_clock(app):
    stamp = daraja.timestamp(NOW.astimezone(farm_timezone()))
    assert stamp == '20260301123015'
    assert daraja.stk_password('174379', 'pk', stamp) == base64.b64encode(b'174379pk20260301123015').decode()


def test_token_uses_basic_auth_and_a_timeout(app):
    with _token() as get:
        assert daraja.access_token(TILL) == 'tok'
    assert get.call_args.args[0] == 'https://api.safaricom.co.ke/oauth/v1/generate?grant_type=client_credentials'
    assert get.call_args.kwargs['timeout'] == daraja.TIMEOUT


def _not_json():
    response = _response(200, None)
    response.json.side_effect = ValueError()
    return response


@pytest.mark.parametrize('side_effect, response', [
    (requests.exceptions.Timeout(), None), (None, _response(401, {})), (None, _not_json()),
])
def test_token_failures_are_unavailable(app, side_effect, response):
    with patch('requests.get', side_effect=side_effect, return_value=response):
        with pytest.raises(DarajaUnavailable):
            daraja.access_token(PAYBILL)


def test_token_needs_credentials(app):
    with patch('requests.get') as get, pytest.raises(DarajaUnavailable):
        daraja.access_token(DarajaCredentials(consumer_key='', consumer_secret='', shortcode='1', passkey='p'))
    get.assert_not_called()


def test_stk_push_paybill(app):
    accepted = {'MerchantRequestID': 'm-1', 'CheckoutRequestID': 'ws_CO_1', 'ResponseCode': '0',
                'CustomerMessage': 'Success. Request accepted for processing'}
    with _token(), patch('requests.post', return_value=_response(200, accepted)) as post:
        result = _push(description='Subscription payment')
    assert (result.checkout_request_id, result.merchant_request_id) == ('ws_CO_1', 'm-1')
    assert post.call_args.args[0] == 'https://sandbox.safaricom.co.ke/mpesa/stkpush/v1/processrequest'
    assert post.call_args.kwargs['headers']['Authorization'] == 'Bearer tok'
    assert post.call_args.kwargs['timeout'] == daraja.TIMEOUT
    assert post.call_args.kwargs['json'] == {
        'BusinessShortCode': '174379', 'Password': base64.b64encode(b'174379pk20260301123015').decode(),
        'Timestamp': '20260301123015', 'TransactionType': 'CustomerPayBillOnline', 'Amount': 1500,
        'PartyA': '254712345678', 'PartyB': '174379', 'PhoneNumber': '254712345678',
        'CallBackURL': 'https://api.example.test/cb/x', 'AccountReference': 'MS-0012', 'TransactionDesc': 'Subscription ',
    }


def test_stk_push_buy_goods_pays_the_till(app):
    accepted = {'CheckoutRequestID': 'ws_CO_2', 'ResponseCode': '0'}
    with _token(), patch('requests.post', return_value=_response(200, accepted)) as post:
        _push(TILL)
    payload = post.call_args.kwargs['json']
    assert (payload['TransactionType'], payload['PartyB'], payload['BusinessShortCode']) == (
        'CustomerBuyGoodsOnline', '5551234', '174379')


def test_stk_push_rejection_carries_darajas_code(app):
    body = {'requestId': 'r', 'errorCode': daraja.INVALID_PHONE, 'errorMessage': 'Bad Request - Invalid PhoneNumber'}
    with _token(), patch('requests.post', return_value=_response(400, body)):
        with pytest.raises(DarajaRejected) as raised:
            _push()
    assert (raised.value.code, raised.value.http_status) == (daraja.INVALID_PHONE, 400)


def test_stk_push_unreachable(app):
    with _token(), patch('requests.post', side_effect=requests.exceptions.ReadTimeout()):
        with pytest.raises(DarajaUnavailable):
            _push()


@pytest.mark.parametrize('status, body, outcome, code', [
    (200, {'ResponseCode': '0', 'ResultCode': '0', 'ResultDesc': 'The service request is processed successfully.'},
     QueryOutcome.SUCCESS, '0'),
    (200, {'ResponseCode': '0', 'ResultCode': '1032', 'ResultDesc': 'Request cancelled by user'}, QueryOutcome.FAILED, '1032'),
    (200, {'ResponseCode': '0', 'ResultCode': 1037, 'ResultDesc': 'DS timeout user cannot be reached'}, QueryOutcome.FAILED, '1037'),
    (500, {'errorCode': '500.001.1001', 'errorMessage': 'The transaction is being processed'}, QueryOutcome.PENDING, None),
])
def test_stk_query_outcomes(app, status, body, outcome, code):
    with _token(), patch('requests.post', return_value=_response(status, body)) as post:
        result = daraja.stk_query(PAYBILL, 'ws_CO_1', now=NOW)
    assert (result.outcome, result.result_code) == (outcome, code)
    assert post.call_args.args[0] == 'https://sandbox.safaricom.co.ke/mpesa/stkpushquery/v1/query'
    assert post.call_args.kwargs['json']['CheckoutRequestID'] == 'ws_CO_1'
    assert post.call_args.kwargs['json']['Password'] == base64.b64encode(b'174379pk20260301123015').decode()


def test_stk_query_unknown_answer_is_a_rejection(app):
    with _token(), patch('requests.post', return_value=_response(400, {'errorCode': '400.002.02', 'errorMessage': 'x'})):
        with pytest.raises(DarajaRejected):
            daraja.stk_query(PAYBILL, 'ws_CO_1', now=NOW)


def test_transaction_date_is_nairobi_time_stored_in_utc(app):
    assert daraja.transaction_time(20261203101530) == datetime(2026, 12, 3, 7, 15, 30, tzinfo=timezone.utc)
    assert daraja.transaction_time('not a date') is None


def test_parse_stk_callback_keeps_no_phone(app):
    body = {'Body': {'stkCallback': {'CheckoutRequestID': 'ws_CO_1', 'ResultCode': 0, 'CallbackMetadata': {'Item': [
        {'Name': 'Amount', 'Value': 1500.0}, {'Name': 'MpesaReceiptNumber', 'Value': 'TLC1ABCD2E'},
        {'Name': 'TransactionDate', 'Value': 20261203101530}, {'Name': 'PhoneNumber', 'Value': 254712345678}]}}}}
    callback = daraja.parse_stk_callback(body)
    assert (callback.checkout_request_id, callback.result_code, callback.amount, callback.receipt) == (
        'ws_CO_1', '0', 1500, 'TLC1ABCD2E')
    assert callback.succeeded
    assert '712345678' not in repr(callback)
    assert daraja.parse_stk_callback({'Body': {}}) is None
    assert daraja.parse_stk_callback(None) is None
