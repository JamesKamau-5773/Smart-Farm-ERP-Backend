"""Pins the old MpesaService (customer payments, Phase 0B, paused): its token, password and STK
push request stay exactly as they were when it moved onto app/services/daraja_client.py.
Every Safaricom call is mocked."""
import base64
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import requests
import time_machine

from app.services.mpesa_service import MpesaService
from tests.base import BaseTestCase

_CONFIG = {
    'MPESA_ENVIRONMENT': 'sandbox',
    'MPESA_CONSUMER_KEY': 'key',
    'MPESA_CONSUMER_SECRET': 'secret',
    'MPESA_BUSINESS_SHORTCODE': '174379',
    'MPESA_PASSKEY': 'passkey',
    'MPESA_CALLBACK_URL': 'https://api.example.test/cb',
}
# 2026-03-01 09:30:15 UTC is 12:30:15 in Nairobi: Daraja's timestamp is farm (Nairobi) time.
_NOW = datetime(2026, 3, 1, 9, 30, 15, tzinfo=timezone.utc)


def _response(status, body):
    response = MagicMock(status_code=status)
    response.json.return_value = body
    if status >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(response=response)
    return response


class MpesaServicePinTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.app.config.update(_CONFIG)

    def test_base_url_by_environment(self):
        self.assertEqual(MpesaService.get_base_url(), 'https://sandbox.safaricom.co.ke')
        self.app.config['MPESA_ENVIRONMENT'] = 'production'
        self.assertEqual(MpesaService.get_base_url(), 'https://api.safaricom.co.ke')

    def test_access_token_uses_basic_auth_on_the_oauth_url(self):
        with patch('requests.get', return_value=_response(200, {'access_token': 'tok'})) as get:
            self.assertEqual(MpesaService.generate_access_token(), 'tok')
        self.assertEqual(get.call_args.args[0],
                         'https://sandbox.safaricom.co.ke/oauth/v1/generate?grant_type=client_credentials')
        self.assertEqual((get.call_args.kwargs['auth'].username, get.call_args.kwargs['auth'].password), ('key', 'secret'))

    def test_access_token_failure_raises_one_generic_error(self):
        for side_effect in (requests.exceptions.ConnectionError(), None):
            with patch('requests.get', side_effect=side_effect, return_value=_response(401, {})):
                with self.assertRaisesRegex(Exception, 'Failed to authenticate with Safaricom Daraja API.'):
                    MpesaService.generate_access_token()
        self.app.config['MPESA_CONSUMER_KEY'] = None
        with patch('requests.get') as get, self.assertRaisesRegex(Exception, 'Failed to authenticate'):
            MpesaService.generate_access_token()
        get.assert_not_called()

    @time_machine.travel(_NOW, tick=False)
    def test_stk_push_request(self):
        accepted = _response(200, {'MerchantRequestID': 'm-1', 'CheckoutRequestID': 'ws_CO_1'})
        with patch('requests.get', return_value=_response(200, {'access_token': 'tok'})), \
                patch('requests.post', return_value=accepted) as post:
            body, status = MpesaService.initiate_stk_push('0712345678', 100, 'ACCOUNT-REFERENCE-LONG', 'Milk payment desc')
        self.assertEqual(status, 200)
        self.assertEqual(body.get_json()['checkout_request_id'], 'ws_CO_1')
        self.assertEqual(post.call_args.args[0], 'https://sandbox.safaricom.co.ke/mpesa/stkpush/v1/processrequest')
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer tok')
        self.assertEqual(post.call_args.kwargs['json'], {
            'BusinessShortCode': '174379',
            'Password': base64.b64encode(b'174379passkey20260301123015').decode(),
            'Timestamp': '20260301123015',
            'TransactionType': 'CustomerPayBillOnline',
            'Amount': 100,
            'PartyA': '254712345678',
            'PartyB': '174379',
            'PhoneNumber': '254712345678',
            'CallBackURL': 'https://api.example.test/cb',
            'AccountReference': 'ACCOUNT-REFE',
            'TransactionDesc': 'Milk payment ',
        })

    def test_stk_push_refusals(self):
        with patch('requests.post') as post:
            response, status = MpesaService.initiate_stk_push('0812345678', 100, 'A', 'B')
            self.assertEqual((status, response.get_json()['code']), (400, 'VALIDATION_ERROR'))
            with patch('requests.get', side_effect=requests.exceptions.ConnectionError()):
                response, status = MpesaService.initiate_stk_push('0712345678', 100, 'A', 'B')
            self.assertEqual((status, response.get_json()['code']), (502, 'UPSTREAM_ERROR'))
        post.assert_not_called()
        self.app.config['MPESA_PASSKEY'] = 'your_passkey'
        response, status = MpesaService.initiate_stk_push('0712345678', 100, 'A', 'B')
        self.assertEqual(status, 400)
        self.assertEqual(response.get_json()['config_issues'], [{'key': 'MPESA_PASSKEY', 'reason': 'placeholder'}])

    def test_stk_push_rejected_and_unreachable(self):
        with patch('requests.get', return_value=_response(200, {'access_token': 'tok'})):
            with patch('requests.post', return_value=_response(400, {'errorCode': '400.002.02'})):
                response, status = MpesaService.initiate_stk_push('0712345678', 100, 'A', 'B')
            self.assertEqual((status, response.get_json()['code']), (400, 'UPSTREAM_ERROR'))
            self.assertEqual(response.get_json()['details'], {'errorCode': '400.002.02'})
            with patch('requests.post', side_effect=requests.exceptions.Timeout()):
                response, status = MpesaService.initiate_stk_push('0712345678', 100, 'A', 'B')
            self.assertEqual((status, response.get_json()['code']), (503, 'SERVICE_UNAVAILABLE'))
