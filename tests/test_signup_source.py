from unittest import mock

from app import db
from app.models.tenant import Tenant
from app.models.user import User
from app.services.signup_source import MAX_LENGTH, SignupSource
from tests.auth_helpers import AuthFlowMixin
from tests.base import BaseTestCase
from tests.test_google_auth import _identity

SOURCE = {
    'utm_source': 'whatsapp',
    'utm_medium': 'group',
    'utm_campaign': 'nakuru-dec',
    'referrer_host': 'l.facebook.com',
    'landing_path': '/features/milk-records',
}


def _tenant_of(phone='+254712345678'):
    user = User.query.filter_by(phone_number=phone).one()
    return db.session.get(Tenant, user.tenant_id)


def _source_of(tenant):
    return {name: getattr(tenant, f'signup_{name}') for name in SOURCE}


class SignupSourceParsingTestCase(BaseTestCase):
    def test_keeps_known_text_fields_trimmed_and_cut(self):
        source = SignupSource.from_payload({
            'utm_source': '  radio  ', 'utm_campaign': 'x' * (MAX_LENGTH + 50), 'landing_path': '/',
            'fbclid': 'dropped', 'referrer_host': 42,
        })
        self.assertEqual(source, SignupSource(utm_source='radio', utm_campaign='x' * MAX_LENGTH, landing_path='/'))

    def test_nothing_usable_is_no_source(self):
        for value in (None, 'whatsapp', ['a'], {}, {'utm_source': '   '}, {'other': 'x'}):
            self.assertIsNone(SignupSource.from_payload(value), value)


class RegistrationSignupSourceTestCase(AuthFlowMixin, BaseTestCase):
    def _register(self, **overrides):
        body = {'farm_name': 'Green Farm', 'full_name': 'Jane Wanjiru', 'phone_number': '0712345678', 'password': 'Maziwa2026x', **overrides}
        return self.client.post('/api/auth/register', json=body)

    def test_registration_keeps_the_source_on_the_tenant(self):
        self.assertEqual(self._register(signup_source=SOURCE).status_code, 201)
        self.assertEqual(_source_of(_tenant_of()), SOURCE)

    def test_registration_without_a_source_leaves_it_empty(self):
        self.assertEqual(self._register().status_code, 201)
        self.assertEqual(_source_of(_tenant_of()), dict.fromkeys(SOURCE))

    def test_a_malformed_source_never_fails_registration(self):
        self.assertEqual(self._register(signup_source='whatsapp').status_code, 201)
        self.assertEqual(_source_of(_tenant_of()), dict.fromkeys(SOURCE))


class GoogleSignupSourceTestCase(AuthFlowMixin, BaseTestCase):
    def setUp(self):
        super().setUp()
        self.configure_channels()

    def test_google_signup_keeps_the_source_on_the_tenant(self):
        with mock.patch('app.api.auth_google.GoogleIdentityProvider.fetch_identity', return_value=_identity()):
            self.client.get('/api/auth/google/callback')
        token = self.client.get('/api/auth/google/pending-signup').get_json()['signup_token']
        signup = self.client.post('/api/auth/google/signup', json={
            'signup_token': token, 'farm_name': 'Gmail Farm', 'phone_number': '0712345678', 'signup_source': SOURCE,
        })
        self.assertEqual(signup.status_code, 201, signup.get_json())
        tenant = Tenant.query.filter(Tenant.name == 'Gmail Farm Tenant').one()
        self.assertEqual(_source_of(tenant), SOURCE)
