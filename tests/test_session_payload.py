"""BR-038: one session payload. /me and every answer that starts a session (login, demo,
two-factor verify, switch farm) carry the same session fields, built by one function, so the
frontend never needs a follow-up /me read."""
from app import db
from app.models.user import Role
from app.services.demo_seed_service import DemoSeedService
from tests.base import BaseTestCase
from tests.factories import make_farm, make_tenant

# What a sign-in answer carries besides the session fields.
SIGN_IN_EXTRAS = {'access_token', 'sub', 'message', 'phone_verification'}


def _bearer(token):
    return {'Authorization': f'Bearer {token}'}


class SessionPayloadTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        # Bearer only: a cookie from an earlier sign-in would win over the header.
        self.client = self.app.test_client(use_cookies=False)

    def _me(self, token):
        response = self.client.get('/api/auth/me', headers=_bearer(token))
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def _assert_is_the_session(self, answer, label):
        """The answer's session fields are exactly what /me says for the session it started."""
        self.assertEqual(answer.status_code, 200, (label, answer.get_json()))
        body = answer.get_json()
        fields = {key: value for key, value in body.items() if key not in SIGN_IN_EXTRAS}
        self.assertEqual(fields, self._me(body['access_token']), label)
        return set(fields)

    def test_login_switch_farm_demo_and_two_factor_carry_the_me_fields(self):
        coop = make_tenant(name='Coop', tenant_type='cooperative')
        make_farm(tenant=coop, name='North')
        second = make_farm(tenant=coop, name='South')
        db.session.commit()
        member = self.create_user(username='coop_farmer', password='password', role=Role.FARMER, tenant=coop)

        login = self.client.post('/api/auth/login', json={'username': member.username, 'password': 'password'})
        keys = {'login': self._assert_is_the_session(login, 'login')}
        switched = self.client.post('/api/auth/switch-farm', headers=_bearer(login.get_json()['access_token']),
                                    json={'farm_id': f'farm_{second.id}'})
        keys['switch-farm'] = self._assert_is_the_session(switched, 'switch-farm')
        self.assertEqual(switched.get_json()['farm_id'], f'farm_{second.id}')

        self.app.config['DEMO_ENABLED'] = True
        DemoSeedService.seed()
        demo = self.client.post('/api/auth/demo', environ_base={'REMOTE_ADDR': '10.99.0.2'})
        keys['demo'] = self._assert_is_the_session(demo, 'demo')

        _, _, recovery_codes = self.platform_admin_session()
        pending = self.client.post('/api/auth/login', json={'username': 'platform_admin', 'password': 'password'})
        verified = self.client.post('/api/auth/mfa/verify', json={'recovery_code': recovery_codes[0]},
                                    headers=_bearer(pending.get_json()['access_token']))
        keys['2fa-verify'] = self._assert_is_the_session(verified, '2fa-verify')
        self.assertTrue(verified.get_json()['mfa_verified'])

        me_keys = set(self._me(login.get_json()['access_token']))
        self.assertEqual({label: k for label, k in keys.items() if k != me_keys}, {})
        for key in ('capabilities', 'page_access', 'account_flags', 'farm_today', 'milking_sessions', 'tenant_type'):
            self.assertIn(key, me_keys)
