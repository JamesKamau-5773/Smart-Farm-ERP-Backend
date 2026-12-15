import hashlib
import logging

from app.utils.rate_limiting import login_identifier_key, recovery_contact_key
from tests.auth_helpers import AuthFlowMixin
from tests.base import BaseTestCase
from tests.log_helpers import logged_text

# Jane's phone in every format a farmer types it; all contain PHONE_DIGITS.
PHONE_FORMATS = ['+254712345678', '0712345678', '254712345678', '712345678']
PHONE_DIGITS = '712345678'
UNKNOWN_EMAIL = 'ratelimit.case@example.test'
ENVELOPE_KEYS = {'code', 'error', 'details', 'fields'}


class AuthRateLimitTestCase(AuthFlowMixin, BaseTestCase):
    def setUp(self):
        super().setUp()
        self.configure_channels()
        self.make_user(username='jane', phone='+254712345678')

    def test_login_is_limited_per_ip(self):
        statuses = [self.login('jane', 'WrongPass123', ip='10.9.0.1').status_code for _ in range(6)]
        self.assertEqual(statuses[:5], [401] * 5)
        self.assertEqual(statuses[5], 429)

    def test_login_is_limited_per_account_across_ips(self):
        # Every phone format counts against the same account bucket.
        formats = ['0712345678', '+254712345678', '254712345678', '712345678']
        statuses = [
            self.login(formats[i % 4], 'WrongPass123', ip=f'10.8.0.{i}').status_code
            for i in range(11)
        ]
        self.assertEqual(statuses[:10], [401] * 10)
        response = self.login('0712345678', 'WrongPass123', ip='10.8.1.1')
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()['code'], 'RATE_LIMITED')
        self.assertIn('Retry-After', response.headers)

    def test_forgot_password_is_limited_per_phone(self):
        def forgot(ip):
            return self.client.post('/api/auth/password/forgot', json={
                'channel': 'whatsapp', 'phone_number': '0712345678',
            }, environ_base={'REMOTE_ADDR': ip}).status_code

        self.assertEqual([forgot(f'10.7.0.{i}') for i in range(3)], [202] * 3)
        self.assertEqual(forgot('10.7.1.1'), 429)

    def test_forgot_password_is_limited_per_ip(self):
        statuses = [
            self.client.post('/api/auth/password/forgot', json={
                'channel': 'whatsapp', 'phone_number': f'07120000{i:02d}',
            }, environ_base={'REMOTE_ADDR': '10.6.0.1'}).status_code
            for i in range(6)
        ]
        self.assertEqual(statuses, [202] * 5 + [429])

    def test_phone_verification_start_is_limited_per_user(self):
        headers = self.bearer('jane', 'OwnerPass123', ip='10.5.0.1')
        statuses = [
            self.client.post('/api/auth/phone/verification', json={}, headers=headers).status_code
            for _ in range(4)
        ]
        self.assertEqual(statuses, [201, 201, 201, 429])


class RateLimitLogPrivacyTestCase(AuthFlowMixin, BaseTestCase):
    """Limiter keys and breach log lines never hold a phone or email; the limits are unchanged."""

    def setUp(self):
        super().setUp()
        self.configure_channels()
        self.make_user(username='jane', phone='+254712345678')

    def _key(self, key_func, body):
        with self.app.test_request_context('/', method='POST', json=body,
                                           environ_base={'REMOTE_ADDR': '10.2.0.1'}):
            return key_func()

    def _forgot_by_email(self, email, ip):
        return self.client.post('/api/auth/password/forgot', json={'channel': 'email', 'email': email},
                                environ_base={'REMOTE_ADDR': ip})

    def _assert_rate_limited(self, response):
        self.assertEqual(response.status_code, 429)
        body = response.get_json()
        self.assertEqual(body['code'], 'RATE_LIMITED')
        self.assertTrue(body['error'])
        self.assertLessEqual(set(body), ENVELOPE_KEYS)

    def test_a_login_breach_logs_no_phone_and_keeps_the_limit(self):
        with self.assertLogs(level=logging.DEBUG) as captured:
            statuses = [
                self.login(PHONE_FORMATS[i % 4], 'WrongPass123', ip=f'10.4.0.{i}').status_code
                for i in range(10)
            ]
            limited = self.login('0712345678', 'WrongPass123', ip='10.4.1.1')

        self.assertEqual(statuses, [401] * 10)
        self._assert_rate_limited(limited)
        self.assertEqual(limited.headers['X-RateLimit-Limit'], '10')
        self.assertTrue(0 < int(limited.headers['Retry-After']) <= 15 * 60)
        [breach] = [record.getMessage() for record in captured.records if record.name == 'flask-limiter']
        self.assertIn('ratelimit 10 per 15 minute (login:', breach)
        self.assertIn('auth.login', breach)
        self.assertNotIn(PHONE_DIGITS, logged_text(captured.records))

    def test_a_recovery_breach_by_email_logs_no_email_and_keeps_the_limit(self):
        with self.assertLogs(level=logging.DEBUG) as captured:
            statuses = [
                self._forgot_by_email(email, f'10.3.0.{i}').status_code
                for i, email in enumerate([UNKNOWN_EMAIL, UNKNOWN_EMAIL.upper(), UNKNOWN_EMAIL])
            ]
            limited = self._forgot_by_email(UNKNOWN_EMAIL, '10.3.1.1')

        self.assertEqual(statuses, [202] * 3)
        self._assert_rate_limited(limited)
        self.assertEqual(limited.headers['X-RateLimit-Limit'], '3')
        [breach] = [record.getMessage() for record in captured.records if record.name == 'flask-limiter']
        self.assertIn('ratelimit 3 per 1 hour (contact:', breach)
        text = logged_text(captured.records).lower()
        self.assertNotIn(UNKNOWN_EMAIL, text)
        self.assertNotIn(UNKNOWN_EMAIL.split('@')[0], text)

    def test_contact_keys_are_keyed_hashes_shared_by_every_format(self):
        login_keys = {self._key(login_identifier_key, {'login': value}) for value in PHONE_FORMATS}
        self.assertEqual(len(login_keys), 1)
        [key] = login_keys
        self.assertTrue(key.startswith('login:'))
        self.assertNotIn(PHONE_DIGITS, key)
        for unkeyed in (b'+254712345678', b'rate-limit:+254712345678'):
            self.assertNotIn(hashlib.sha256(unkeyed).hexdigest(), key)

        recovery_keys = {
            self._key(recovery_contact_key, {'email': value}) for value in (UNKNOWN_EMAIL, UNKNOWN_EMAIL.upper())
        }
        self.assertEqual(len(recovery_keys), 1)
        [recovery_key] = recovery_keys
        self.assertTrue(recovery_key.startswith('contact:'))
        self.assertNotIn('example.test', recovery_key)

        self.assertEqual(self._key(login_identifier_key, {}), 'ip:10.2.0.1')
        self.assertEqual(self._key(recovery_contact_key, {}), 'ip:10.2.0.1')

        self.app.config['AUTH_CODE_PEPPER'] = 'another-auth-code-pepper-at-least-thirty-two-chars'
        self.assertNotEqual(self._key(login_identifier_key, {'login': '0712345678'}), key)

    def test_contact_keys_fail_loudly_without_the_pepper(self):
        for missing in (None, ''):
            self.app.config['AUTH_CODE_PEPPER'] = missing
            for key_func, body in ((login_identifier_key, {'login': '0712345678'}),
                                   (recovery_contact_key, {'phone_number': '0712345678'})):
                with self.assertRaisesRegex(RuntimeError, 'AUTH_CODE_PEPPER'):
                    self._key(key_func, body)

        with self.assertLogs(level=logging.DEBUG) as captured:
            response = self.login('0712345678', 'WrongPass123', ip='10.2.1.1')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['code'], 'INTERNAL_ERROR')
        self.assertNotIn(PHONE_DIGITS, logged_text(captured.records))
