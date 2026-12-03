"""The subscription write gate: READ_ONLY farms can read but not write, before idempotency, for
every role; the registry agrees; and a ratchet over every write route in the app."""
from datetime import timedelta
from decimal import Decimal

from werkzeug.routing import IntegerConverter

from app import db
from app.models.idempotency import IdempotencyRecord
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.user import Role
from app.services import access_policy
from app.services.subscription_access_policy import PAY_ENDPOINTS, WRITE_ALLOWED_ENDPOINTS, write_refused
from app.services.subscription_status import Status
from app.utils.clock import farm_today
from tests.base import BaseTestCase

WRITE_METHODS = ('POST', 'PUT', 'PATCH', 'DELETE')
SETTINGS = {'milking_sessions': ['Morning', 'Evening']}


class ReadOnlyFarmTestCase(BaseTestCase):
    """The default tenant is READ_ONLY: subscriptions started yesterday and its owner's phone had
    already used a trial (no trial, no grace)."""

    def setUp(self):
        super().setUp()
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)
        db.session.add(SubscriptionLedgerEntry(tenant_id=self.tenant_id, kind=LedgerKind.TRIAL_GRANT, days=0))
        db.session.commit()

    def renew(self):
        db.session.add(SubscriptionLedgerEntry(
            tenant_id=self.tenant_id, kind=LedgerKind.PAYMENT, months=1,
            amount_kes=Decimal('1500'), quoted_amount_kes=Decimal('1500')))
        db.session.commit()

    def assert_read_only(self, response):
        self.assertEqual(response.status_code, 402, response.get_json())
        body = response.get_json()
        self.assertEqual(body['code'], 'SUBSCRIPTION_READ_ONLY')
        self.assertEqual(body['details']['status'], 'READ_ONLY')
        self.assertTrue(body['details']['read_only_since'].endswith('Z'))


class GateTestCase(ReadOnlyFarmTestCase):

    def test_reads_pass_and_writes_are_refused(self):
        headers = self.get_auth_headers(Role.FARMER)
        self.assertEqual(self.client.get('/api/farm/settings', headers=headers).status_code, 200)
        self.assert_read_only(self.client.patch('/api/farm/settings', json=SETTINGS, headers=headers))

    def test_staff_are_refused_too(self):
        headers = self.get_auth_headers(Role.FARM_HAND)
        self.assert_read_only(self.client.post('/api/v1/tasks/999/complete', json={}, headers=headers))

    def test_a_farm_hand_still_sees_heats_due(self):
        headers = self.get_auth_headers(Role.FARM_HAND)
        self.assertEqual(self.client.get('/api/v1/breeding/heats-due', headers=headers).status_code, 200)
        capabilities = self.client.get('/api/auth/me', headers=headers).get_json()['capabilities']
        self.assertIn('breeding.heats_due.view', capabilities)
        self.assertNotIn('tasks.complete', capabilities)   # a write: absent while READ_ONLY
        self.assertNotIn('breeding.heat_observation.create', capabilities)
        self.assert_read_only(self.client.post('/api/v1/breeding/heat-observations', json={}, headers=headers))

    def test_own_profile_and_password_and_sign_out_still_work(self):
        headers = self.get_auth_headers(Role.FARMER)
        self.assertNotEqual(self.client.patch('/api/auth/me', json={}, headers=headers).status_code, 402)
        self.assertNotEqual(self.client.post('/api/auth/password', json={}, headers=headers).status_code, 402)
        self.assertEqual(self.client.post('/api/auth/logout', headers=headers).status_code, 200)

    def test_a_refused_write_keeps_its_idempotency_key_for_after_renewal(self):
        headers = {**self.get_auth_headers(Role.FARMER), 'Idempotency-Key': 'settings-1'}
        self.assert_read_only(self.client.patch('/api/farm/settings', json=SETTINGS, headers=headers))
        self.assertEqual(IdempotencyRecord.query.count(), 0)

        self.renew()
        retried = self.client.patch('/api/farm/settings', json=SETTINGS, headers=headers)
        self.assertEqual(retried.status_code, 200, retried.get_json())
        self.assertEqual(retried.headers.get('Idempotency-Replayed'), 'false')
        self.assertEqual(IdempotencyRecord.query.count(), 1)

    def test_nothing_is_gated_without_a_launch_date(self):
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = None
        headers = self.get_auth_headers(Role.FARMER)
        self.assertEqual(self.client.patch('/api/farm/settings', json=SETTINGS, headers=headers).status_code, 200)
        caps = self.client.get('/api/auth/me', headers=headers).get_json()['capabilities']
        self.assertNotIn('subscription.pay', caps)
        self.assertIn('farm.settings.update', caps)


class RegistryRuleTestCase(ReadOnlyFarmTestCase):

    def _capabilities(self, headers):
        return set(self.client.get('/api/auth/me', headers=headers).get_json()['capabilities'])

    def test_write_capabilities_are_absent_while_read_only(self):
        headers = self.get_auth_headers(Role.FARMER)
        caps = self._capabilities(headers)
        writes = {action.name for action in access_policy.actions() if action.writes}
        self.assertFalse(caps & writes, caps)
        self.assertIn('subscription.pay', caps)
        self.assertIn('units.list', caps)

        self.renew()
        caps = self._capabilities(headers)
        self.assertIn('farm.settings.update', caps)
        self.assertIn('subscription.pay', caps)

    def test_subscription_pay_is_for_farm_administrators_only(self):
        self.assertIn('subscription.pay', self._capabilities(self.get_auth_headers(Role.FARM_ADMIN)))
        self.assertNotIn('subscription.pay', self._capabilities(self.get_auth_headers(Role.FARM_MANAGER)))
        self.assertNotIn('subscription.pay', self._capabilities(self.get_auth_headers(Role.FARM_HAND)))

    def test_platform_admin_is_exempt(self):
        headers, _, _ = self.platform_admin_session()
        self.client.delete_cookie('access_token_cookie')
        caps = self._capabilities(headers)
        self.assertEqual(caps, {'staff.password_reset'})


class RatchetTestCase(ReadOnlyFarmTestCase):
    """Every write route in the app is refused for a READ_ONLY farm unless it is on the
    justified allowlist (app/services/subscription_access_policy.py)."""

    @staticmethod
    def _path(rule):
        values = {name: 1 if isinstance(converter, IntegerConverter) else 'x'
                  for name, converter in rule._converters.items()}
        return rule.build(values, append_unknown=False)[1]

    def test_every_write_route_is_gated_or_allowlisted(self):
        headers = self.get_auth_headers(Role.FARMER)
        unguarded, write_endpoints = [], set()
        for rule in self.app.url_map.iter_rules():
            for method in sorted(set(rule.methods) & set(WRITE_METHODS)):
                write_endpoints.add(rule.endpoint)
                if rule.endpoint in WRITE_ALLOWED_ENDPOINTS:
                    self.assertFalse(write_refused(method, rule.endpoint, Status.READ_ONLY))
                    self.assertFalse(write_refused(method, rule.endpoint, Status.NOT_STARTED))
                    continue
                if rule.endpoint in PAY_ENDPOINTS:
                    # Paying ends READ_ONLY; a NOT_STARTED farm has nothing to pay for yet.
                    self.assertFalse(write_refused(method, rule.endpoint, Status.READ_ONLY))
                    self.assertTrue(write_refused(method, rule.endpoint, Status.NOT_STARTED))
                    continue
                response = self.client.open(self._path(rule), method=method, json={}, headers=headers)
                if response.status_code != 402:
                    unguarded.append(f'{method} {rule.rule} ({rule.endpoint}): {response.status_code}')
        self.assertEqual(unguarded, [], 'Gate these routes or add them, with a reason, to WRITE_ALLOWED_ENDPOINTS')
        self.assertGreater(len(write_endpoints), 100)

        stale = (set(WRITE_ALLOWED_ENDPOINTS) | set(PAY_ENDPOINTS)) - write_endpoints
        self.assertEqual(stale, set(), 'Allowlisted endpoints that no longer exist (or take no writes)')
        self.assertEqual(set(WRITE_ALLOWED_ENDPOINTS) & set(PAY_ENDPOINTS), set())
        for endpoint, reason in {**WRITE_ALLOWED_ENDPOINTS, **PAY_ENDPOINTS}.items():
            self.assertTrue(reason.strip(), endpoint)
