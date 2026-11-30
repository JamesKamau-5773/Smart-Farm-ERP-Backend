"""The trial starts when the owner's phone is verified, on every sign-up path (Phase 2b).

No TRIAL_GRANT is written at sign-up. A farm created on or after the launch is NOT_STARTED
(viewable, not changeable) until its owner verifies their phone; the grant then carries the hash
of the verified phone and counts from that farm day. The demo is never gated.
"""
from datetime import timedelta
from itertools import count
from unittest import mock

from app import db
from app.models.idempotency import IdempotencyRecord
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.supply import InventoryItem
from app.models.tenant import Tenant
from app.models.user import Role, User
from app.services import subscription_service
from app.services.demo_account import DemoAccount
from app.services.demo_seed_service import DemoSeedService
from app.services.google_identity_provider import GoogleIdentity
from app.utils.clock import farm_day_last_second, farm_today, to_farm_date, utc_now
from tests.auth_helpers import AuthFlowMixin
from tests.base import BaseTestCase

PHONE = '+254712345678'
PHONE_WA = '254712345678'
PASSWORD = 'A-very-long-passphrase-2027'
_message_ids = count(1)
INVENTORY_ITEM = {'name': 'Salt lick', 'category': 'Supplement', 'unit': 'kg', 'minimum_threshold': 1}


def _bearer(token):
    return {'Authorization': f'Bearer {token}'}


class _SignupFlow(AuthFlowMixin, BaseTestCase):
    """Subscriptions started yesterday; helpers to sign up and verify. No tests of its own."""

    def setUp(self):
        super().setUp()
        self.configure_channels()
        self.client = self.app.test_client(use_cookies=False)
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)

    # -- helpers -------------------------------------------------------------------------------

    def _register(self, phone=PHONE, farm_name='Kamau Dairy'):
        response = self.client.post('/api/auth/register', json={
            'farm_name': farm_name, 'name': 'Wanjiru Kamau', 'phone_number': phone, 'password': PASSWORD,
        })
        self.assertIn(response.status_code, (200, 201), response.get_json())
        body = response.get_json()
        return body, db.session.get(User, body['id'])

    def _google_signup(self, phone=PHONE, sub='google-sub-1', email='jane@gmail.com'):
        identity = GoogleIdentity(subject=sub, email=email, email_verified=True, name='Jane Gmail')
        client = self.app.test_client()   # the sign-up ticket travels in a cookie
        with mock.patch('app.api.auth_google.GoogleIdentityProvider.fetch_identity', return_value=identity):
            client.get('/api/auth/google/callback')
        ticket = client.get('/api/auth/google/pending-signup').get_json()['signup_token']
        response = client.post('/api/auth/google/signup', json={
            'signup_token': ticket, 'farm_name': 'Gmail Farm', 'phone_number': phone,
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        body = response.get_json()
        return body, db.session.get(User, body['id'])

    def _verify(self, headers, sender=PHONE_WA):
        start = self.client.post('/api/auth/phone/verification', json={}, headers=headers)
        self.assertEqual(start.status_code, 201, start.get_json())
        self.post_whatsapp(sender, start.get_json()['message_text'], message_id=f'wamid-{next(_message_ids)}')
        db.session.expire_all()

    def _grants(self, tenant_id):
        return SubscriptionLedgerEntry.query.filter_by(tenant_id=tenant_id, kind=LedgerKind.TRIAL_GRANT).all()

    def _status(self, headers):
        return self.client.get('/api/auth/me', headers=headers).get_json()['subscription']['status']


@mock.patch('app.services.whatsapp_message_service.send_message')
class TrialAtPhoneVerificationTestCase(_SignupFlow):

    # -- password sign-up ----------------------------------------------------------------------

    def test_password_signup_starts_the_trial_at_phone_verification(self, _send):
        body, owner = self._register()
        headers = _bearer(body['access_token'])
        self.assertEqual(self._grants(owner.tenant_id), [])
        self.assertEqual(body['subscription']['status'], 'NOT_STARTED')
        self.assertIsNone(body['subscription']['trial_ends_at'])
        self.assertEqual(body['auth_state'], 'ACTIVE')   # the sign-up screens are unchanged

        refused = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertEqual((refused.status_code, refused.get_json()['code']), (403, 'SUBSCRIPTION_NOT_STARTED'))
        self.assertEqual(refused.get_json()['details'], {'status': 'NOT_STARTED'})
        caps = set(self.client.get('/api/auth/me', headers=headers).get_json()['capabilities'])
        self.assertNotIn('inventory.movement.record', caps)

        self._verify(headers)

        [grant] = self._grants(owner.tenant_id)
        self.assertEqual(grant.days, 30)
        self.assertEqual(grant.trial_phone_hash, subscription_service.trial_phone_hash(PHONE))
        self.assertEqual(to_farm_date(grant.effective_at), farm_today())
        self.assertEqual(self._status(headers), 'TRIAL')
        allowed = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertNotIn(allowed.get_json().get('code'), {'SUBSCRIPTION_NOT_STARTED', 'SUBSCRIPTION_READ_ONLY'})

    # -- Google sign-up ------------------------------------------------------------------------

    def test_google_signup_starts_the_trial_at_phone_verification(self, _send):
        body, owner = self._google_signup()
        headers = _bearer(body['access_token'])
        self.assertEqual(body['auth_state'], 'PHONE_VERIFICATION_REQUIRED')   # gated as before
        self.assertEqual(self._grants(owner.tenant_id), [])
        self.assertEqual(body['subscription']['status'], 'NOT_STARTED')

        self.post_whatsapp(PHONE_WA, body['phone_verification']['message_text'])
        db.session.expire_all()

        [grant] = self._grants(owner.tenant_id)
        self.assertEqual(grant.days, 30)
        self.assertEqual(grant.trial_phone_hash, subscription_service.trial_phone_hash(PHONE))
        me = self.client.get('/api/auth/me', headers=headers).get_json()
        self.assertEqual((me['auth_state'], me['subscription']['status']), ('ACTIVE', 'TRIAL'))

    # -- the one-trial-per-phone rule ----------------------------------------------------------

    def test_a_verified_phone_that_already_had_a_trial_gets_none(self, _send):
        earlier = Tenant(name='Earlier farm', tenant_type='single')
        db.session.add(earlier)
        db.session.flush()
        subscription_service.grant_trial(earlier, PHONE)
        db.session.commit()

        body, owner = self._register()
        headers = _bearer(body['access_token'])
        self._verify(headers)

        [grant] = self._grants(owner.tenant_id)
        self.assertEqual((grant.days, grant.reason), (0, 'phone_already_had_trial'))
        self.assertEqual(self._status(headers), 'READ_ONLY')
        refused = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertEqual((refused.status_code, refused.get_json()['code']), (402, 'SUBSCRIPTION_READ_ONLY'))

    def test_a_typed_but_unverified_number_uses_no_trial(self, _send):
        # Someone types this number at sign-up and never verifies it: no grant, nothing used up.
        _, squatter = self._register(farm_name='Typed Farm')
        self.assertFalse(squatter.phone_verified)
        self.assertEqual(self._grants(squatter.tenant_id), [])

        # The number's real owner signs up with Google and proves it: a full trial.
        body, owner = self._google_signup()
        self.post_whatsapp(PHONE_WA, body['phone_verification']['message_text'])
        db.session.expire_all()

        [grant] = self._grants(owner.tenant_id)
        self.assertEqual(grant.days, 30)
        self.assertEqual(db.session.get(User, owner.id).phone_number, PHONE)
        self.assertIsNone(db.session.get(User, squatter.id).phone_number)   # reclaimed
        self.assertEqual(self._grants(squatter.tenant_id), [])

    # -- who and which farms -------------------------------------------------------------------

    def test_only_the_owner_starts_the_trial(self, _send):
        body, owner = self._register()
        member = self.make_user(username='hand', role=Role.FARM_HAND, phone='+254722000111',
                                tenant=db.session.get(Tenant, owner.tenant_id))
        self._verify(self.bearer('hand', 'OwnerPass123'), sender='254722000111')
        self.assertTrue(db.session.get(User, member.id).phone_verified)
        self.assertEqual(self._grants(owner.tenant_id), [])

        self._verify(_bearer(body['access_token']))
        self.assertEqual(len(self._grants(owner.tenant_id)), 1)

    def test_a_farm_created_before_launch_keeps_its_derived_trial(self, _send):
        body, owner = self._register()
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() + timedelta(days=1)
        headers = _bearer(body['access_token'])
        self._verify(headers)
        self.assertEqual(self._grants(owner.tenant_id), [])

        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today()
        tenant = db.session.get(Tenant, owner.tenant_id)
        tenant.created_at = tenant.created_at - timedelta(days=1)
        db.session.commit()
        self.assertEqual(self._status(headers), 'TRIAL')


@mock.patch('app.services.whatsapp_message_service.send_message')
class TrialLengthAndQueuedWritesTestCase(_SignupFlow):
    """End to end: the session shows the trial that verification starts (60 days for a founding
    farm, 30 otherwise), and a write refused while NOT_STARTED is kept for after verification."""

    @staticmethod
    def _day_end(day):
        return subscription_service.iso_instant(farm_day_last_second(day))

    def _verified_owner_session(self):
        body, _ = self._register()
        headers = _bearer(body['access_token'])
        self.assertEqual(body['subscription']['status'], 'NOT_STARTED')
        self._verify(headers)
        return headers

    def test_a_founding_farm_gets_60_days_from_verification(self, _send):
        # Created the day after the launch (inside the 60-day window) and among the first 100.
        sub = self.client.get('/api/auth/me', headers=self._verified_owner_session()).get_json()['subscription']
        self.assertEqual((sub['status'], sub['is_founding'], sub['days_left']), ('TRIAL', True, 60))
        self.assertEqual(sub['trial_ends_at'], self._day_end(farm_today() + timedelta(days=59)))
        self.assertEqual(sub['period_ends_at'], sub['trial_ends_at'])

    def test_a_farm_created_after_the_founding_window_gets_30_days(self, _send):
        # Created 60 days after the launch: past the founding window.
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=60)
        sub = self.client.get('/api/auth/me', headers=self._verified_owner_session()).get_json()['subscription']
        self.assertEqual((sub['status'], sub['is_founding'], sub['days_left']), ('TRIAL', False, 30))
        self.assertEqual(sub['trial_ends_at'], self._day_end(farm_today() + timedelta(days=29)))

    def test_a_farm_past_the_founding_cap_gets_30_days(self, _send):
        # Created after the launch, inside the 60-day window, but 100 non-exempt farms came first.
        earlier = utc_now() - timedelta(days=30)
        db.session.add_all([Tenant(name=f'Earlier {n}', created_at=earlier) for n in range(100)])
        db.session.commit()
        sub = self.client.get('/api/auth/me', headers=self._verified_owner_session()).get_json()['subscription']
        self.assertEqual((sub['status'], sub['is_founding'], sub['days_left']), ('TRIAL', False, 30))
        self.assertEqual(sub['trial_ends_at'], self._day_end(farm_today() + timedelta(days=29)))

    def test_a_refused_write_is_retried_with_its_key_after_verification_once(self, _send):
        body, owner = self._register()
        headers = {**_bearer(body['access_token']), 'Idempotency-Key': 'queued-item-1'}

        refused = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertEqual((refused.status_code, refused.get_json()['code']), (403, 'SUBSCRIPTION_NOT_STARTED'))
        self.assertEqual(IdempotencyRecord.query.count(), 0)   # the key was not used up

        self._verify(_bearer(body['access_token']))

        retried = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertEqual(retried.status_code, 201, retried.get_json())
        self.assertEqual(retried.headers.get('Idempotency-Replayed'), 'false')
        again = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertEqual(again.status_code, 201)
        self.assertEqual(again.headers.get('Idempotency-Replayed'), 'true')
        self.assertEqual(InventoryItem.query.filter_by(tenant_id=owner.tenant_id, name='Salt lick').count(), 1)
        self.assertEqual(IdempotencyRecord.query.count(), 1)


class DemoIsNeverPhoneGatedTestCase(BaseTestCase):
    """The demo has no phone: no NOT_STARTED, no PHONE_VERIFICATION_REQUIRED, no phone prompt."""

    def setUp(self):
        super().setUp()
        self.client = self.app.test_client(use_cookies=False)
        self.app.config['DEMO_ENABLED'] = True
        DemoSeedService.seed()
        # Subscriptions have started and the demo was created after the launch, with no grant.
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)

    def _start(self):
        response = self.client.post('/api/auth/demo', environ_base={'REMOTE_ADDR': '10.88.0.1'})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def test_a_demo_session_can_write_what_the_demo_allows_and_asks_for_no_phone(self):
        body = self._start()
        headers = _bearer(body['access_token'])
        self.assertIsNone(DemoAccount.owner().phone_number)

        for payload in (body, self.client.get('/api/auth/me', headers=headers).get_json()):
            self.assertEqual(payload['auth_state'], 'ACTIVE')
            self.assertFalse(payload['account_flags']['needs_phone'])
            self.assertIsNone(payload['account_flags']['phone_verified'])
            self.assertEqual(payload['subscription']['status'], 'EXEMPT')

        # A farm write is refused by the demo's own read-only rule, never by the phone or trial gate.
        farm_write = self.client.post('/api/inventory/items', json=INVENTORY_ITEM, headers=headers)
        self.assertEqual(farm_write.get_json()['code'], 'DEMO_READ_ONLY')

        # The writes a demo session may make go through.
        restart = self.client.post('/api/auth/demo', headers=headers, environ_base={'REMOTE_ADDR': '10.88.0.2'})
        self.assertEqual(restart.status_code, 200, restart.get_json())
        logout = self.client.post('/api/auth/logout', headers=_bearer(restart.get_json()['access_token']))
        self.assertEqual(logout.status_code, 200, logout.get_json())


class ChecklistOwnerCountTestCase(AuthFlowMixin, BaseTestCase):
    """The read-only count in docs/production-checklist.md (Phase 2b) runs and agrees with the
    owner rule in the code (the first account created in the tenant)."""

    def _checklist_sql(self):
        import pathlib
        import re
        text = pathlib.Path(__file__).resolve().parents[1].joinpath('docs/production-checklist.md').read_text()
        section = text.split('## Phase 2b', 1)[1]
        return re.search(r'BEGIN READ ONLY;\n(.*?)ROLLBACK;', section, re.S).group(1)

    def test_the_count_matches_the_owner_rule(self):
        from sqlalchemy import text

        def tenant(name):
            row = Tenant(name=name, tenant_type='single')
            db.session.add(row)
            db.session.flush()
            return row

        no_phone, unverified, verified = tenant('No phone'), tenant('Unverified'), tenant('Verified')
        self.make_user(username='a', tenant=no_phone)
        self.make_user(username='a2', tenant=no_phone, phone='+254700000011', phone_verified=True)  # not the owner
        self.make_user(username='b', tenant=unverified, phone='+254700000012')
        self.make_user(username='c', tenant=verified, phone='+254700000013', phone_verified=True)
        db.session.commit()

        expected_no_phone = expected_unverified = 0
        for row in Tenant.query.filter(Tenant.is_demo.is_(False), Tenant.is_platform.is_(False)):
            owner_id = subscription_service.tenant_owner_id(row.id)
            if owner_id is None:
                continue
            owner = db.session.get(User, owner_id)
            expected_no_phone += owner.phone_number is None
            expected_unverified += owner.phone_number is not None and not owner.phone_verified

        counts = db.session.execute(text(self._checklist_sql())).one()
        self.assertEqual(tuple(counts), (expected_no_phone, expected_unverified))
        self.assertGreaterEqual(counts[0], 1)
        self.assertGreaterEqual(counts[1], 1)
