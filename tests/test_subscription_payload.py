"""The `subscription` object of the session payload (/me and every sign-in answer)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import time_machine

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.services.subscription_service import PAYLOAD_FIELDS
from tests.base import BaseTestCase
from tests.factories import make_cow
from app.utils.clock import farm_today


def _bearer(token):
    return {'Authorization': f'Bearer {token}'}


class SubscriptionPayloadTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.client = self.app.test_client(use_cookies=False)
        self.create_user(username='owner', password='password', role='FARMER')

    def _login(self):
        response = self.client.post('/api/auth/login', json={'username': 'owner', 'password': 'password'})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def _me(self, token):
        return self.client.get('/api/auth/me', headers=_bearer(token)).get_json()

    def test_null_until_subscriptions_start(self):
        login = self._login()
        self.assertIn('subscription', login)
        self.assertIsNone(login['subscription'])
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() + timedelta(days=1)
        self.assertIsNone(self._me(login['access_token'])['subscription'])

    def test_a_founding_farm_in_its_trial(self):
        # Launch 2027-01-01; this farm was created 2026-12-01 (before launch): 60 days from launch.
        self.tenant.created_at = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
        for n in range(11):
            make_cow(tenant=self.tenant, tag_number=f'C-{n}')
        db.session.commit()
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = datetime(2027, 1, 1).date()
        with time_machine.travel(datetime(2027, 1, 10, 6, tzinfo=timezone.utc), tick=False):
            login = self._login()
            me = self._me(login['access_token'])
        self.assertEqual(login['subscription'], me['subscription'])
        self.assertEqual(me['subscription'], {
            'status': 'TRIAL',
            'farm_code': self.tenant.farm_code,
            'tier': 'MEDIUM',
            'active_cows': 11,
            'trial_ends_at': '2027-03-01T20:59:59Z',
            'period_ends_at': '2027-03-01T20:59:59Z',
            'grace_ends_at': '2027-03-04T20:59:59Z',
            'read_only_since': None,
            'days_left': 51,
            'is_founding': True,
            'price_lock_until': None,
            'monthly_price_kes': 2500,
            'yearly_price_kes': 25000,
            'credit_balance_kes': 0,
            'last_plan': None,
        })

    def test_read_only_and_after_a_payment(self):
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)
        db.session.add(SubscriptionLedgerEntry(tenant_id=self.tenant_id, kind=LedgerKind.TRIAL_GRANT, days=0))
        db.session.commit()
        token = self._login()['access_token']
        read_only = self._me(token)['subscription']
        self.assertEqual((read_only['status'], read_only['days_left']), ('READ_ONLY', 0))
        self.assertIsNone(read_only['trial_ends_at'])
        self.assertTrue(read_only['read_only_since'].endswith('T21:00:00Z'))

        db.session.add(SubscriptionLedgerEntry(
            tenant_id=self.tenant_id, kind=LedgerKind.PAYMENT, months=12, amount_kes=Decimal('15500'),
            quoted_amount_kes=Decimal('15000')))
        db.session.commit()
        active = self._me(token)['subscription']
        self.assertEqual(active['status'], 'ACTIVE')
        self.assertIsNone(active['read_only_since'])
        self.assertEqual(active['credit_balance_kes'], 500)
        self.assertEqual(active['last_plan'], 'YEARLY')
        self.assertIsNotNone(active['price_lock_until'])  # the first farm is a founding farm

    def test_the_platform_admin_is_exempt(self):
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today()
        headers, _, _ = self.platform_admin_session()
        subscription = self.client.get('/api/auth/me', headers=headers).get_json()['subscription']
        self.assertEqual(subscription, {**dict.fromkeys(PAYLOAD_FIELDS), 'status': 'EXEMPT'})
