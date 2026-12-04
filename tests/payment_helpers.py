"""Shared set-up for the subscription payment tests: M-Pesa configured, every Daraja call mocked."""
from datetime import timedelta
from unittest.mock import patch

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.user import Role
from app.services.daraja_client import QueryOutcome, StkPushAccepted, StkQueryResult
from app.utils.clock import farm_today
from tests.base import BaseTestCase

CALLBACK_TOKEN = 'callback-token-that-is-long-and-random-0123456789'
MPESA_CONFIG = {
    'SUBSCRIPTION_MPESA_ENVIRONMENT': 'sandbox',
    'SUBSCRIPTION_MPESA_CONSUMER_KEY': 'key',
    'SUBSCRIPTION_MPESA_CONSUMER_SECRET': 'secret',
    'SUBSCRIPTION_MPESA_SHORTCODE': '174379',
    'SUBSCRIPTION_MPESA_PASSKEY': 'passkey',
    'SUBSCRIPTION_MPESA_CALLBACK_BASE_URL': 'https://api.example.test',
    'SUBSCRIPTION_MPESA_CALLBACK_TOKEN': CALLBACK_TOKEN,
}
PHONE = '+254712345678'


def accepted(checkout_id='ws_CO_0001'):
    return StkPushAccepted(merchant_request_id='m-1', checkout_request_id=checkout_id, customer_message='ok')


def query_result(outcome=QueryOutcome.SUCCESS, code='0'):
    return StkQueryResult(outcome, None if outcome == QueryOutcome.PENDING else code, 'desc')


def mock_push(**kwargs):
    kwargs.setdefault('return_value', accepted())
    return patch('app.services.daraja_client.stk_push', **kwargs)


def mock_query(**kwargs):
    kwargs.setdefault('return_value', query_result())
    return patch('app.services.daraja_client.stk_query', **kwargs)


class PaymentTestCase(BaseTestCase):
    """The default tenant is in its trial (created before yesterday's launch); M-Pesa is configured."""

    def setUp(self):
        super().setUp()
        self.app.config.update(MPESA_CONFIG)
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)
        self.tenant.created_at = self.tenant.created_at - timedelta(days=2)
        db.session.commit()

    def make_read_only(self):
        # Created on or after the launch, and its owner's phone already had a trial: no trial at all.
        self.tenant.created_at = self.tenant.created_at + timedelta(days=2)
        db.session.add(SubscriptionLedgerEntry(tenant_id=self.tenant_id, kind=LedgerKind.TRIAL_GRANT, days=0))
        db.session.commit()

    def owner_headers(self, *, key='pay-1', role=Role.FARMER, phone=PHONE):
        headers = self.get_auth_headers(role)
        if phone:
            self.auth_user.phone_number = phone
            self.auth_user.phone_verified = True
            db.session.commit()
        return {**headers, 'Idempotency-Key': key} if key else headers

    def start(self, headers, body=None):
        return self.client.post('/api/subscription/payments', json=body or {'plan': 'MONTHLY'}, headers=headers)
