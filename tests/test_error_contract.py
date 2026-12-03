"""The one error contract (app/utils/api_errors.py): {"code": str, "error": str, "details"?: {}}."""
import ast
import pathlib
import unittest
from datetime import timedelta

from flask import jsonify
from flask_jwt_extended import create_access_token

from app.utils.api_errors import ErrorCode, ErrorEnvelopeViolation, error_specs, spec_for
from app.utils.error_docs import DOCS_PATH, render
from tests.base import BaseTestCase

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class RegistryTestCase(unittest.TestCase):

    def test_docs_are_generated_from_the_registry(self):
        self.assertEqual((REPO_ROOT / DOCS_PATH).read_text(), render(), 'Run `flask errors docs`')

    def test_codes_are_unique_upper_snake_strings(self):
        codes = [spec.code for spec in error_specs()]
        self.assertEqual(len(codes), len(set(codes)))
        for code in codes:
            self.assertRegex(code, r'^[A-Z][A-Z0-9_]+$')

    def test_subscription_codes(self):
        # Phase 2 returns SUBSCRIPTION_READ_ONLY, Phase 4 the payment codes; GRACE stays informational.
        self.assertEqual(spec_for('SUBSCRIPTION_READ_ONLY').status, 402)
        self.assertFalse(spec_for('SUBSCRIPTION_READ_ONLY').reserved)
        self.assertTrue(spec_for('SUBSCRIPTION_GRACE').reserved)
        for code, status in (('MPESA_NOT_CONFIGURED', 503), ('SUBSCRIPTION_PAYMENT_PENDING', 409),
                             ('MPESA_REQUEST_FAILED', 502), ('MPESA_PHONE_REJECTED', 422)):
            self.assertEqual((spec_for(code).status, spec_for(code).reserved), (status, False), code)
        for dropped in ('PLAN_LIMIT_REACHED', 'FEATURE_NOT_IN_PLAN', 'SUBSCRIPTION_EXPIRED'):
            self.assertIsNone(spec_for(dropped))

    def test_no_ad_hoc_error_responses_in_app_code(self):
        offenders = []
        for path in sorted((REPO_ROOT / 'app').rglob('*.py')):
            if path.name == 'api_errors.py':
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'jsonify'
                        and node.args and isinstance(node.args[0], ast.Dict)
                        and any(getattr(key, 'value', None) == 'error' for key in node.args[0].keys)):
                    offenders.append(f'{path.relative_to(REPO_ROOT)}:{node.lineno}')
        self.assertEqual(offenders, [], 'Use error_response(...) or raise ApiError(...)')


    def test_every_literal_code_in_app_code_is_registered(self):
        raising = {'ApiError', 'AuthError', 'error_response', 'error_body', '_unprocessable'}
        unregistered = []
        for path in sorted((REPO_ROOT / 'app').rglob('*.py')):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
                candidates = [node.args[0]] if name in raising and node.args else []
                candidates += [k.value for k in node.keywords if k.arg == 'code']
                for arg in candidates:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and spec_for(arg.value) is None:
                        unregistered.append(f'{path.relative_to(REPO_ROOT)}:{node.lineno} {arg.value}')
        self.assertEqual(unregistered, [], 'Register the code in app/utils/api_errors.py')

class HandlersTestCase(BaseTestCase):

    def _envelope(self, response, status, code, error=None):
        self.assertEqual(response.status_code, status)
        body = response.get_json()
        self.assertEqual(body['code'], code)
        self.assertIsInstance(body['error'], str)
        if error is not None:
            self.assertEqual(body['error'], error)
        return body

    def test_framework_errors_keep_their_texts_with_string_codes(self):
        self._envelope(self.client.get('/no-such-route'), 404, ErrorCode.NOT_FOUND, 'Resource not found.')
        self._envelope(self.client.post('/health'), 405, ErrorCode.METHOD_NOT_ALLOWED, 'Method not allowed for this endpoint.')

    def test_unhandled_exceptions_are_internal_errors(self):
        self.app.testing = False

        @self.app.route('/boom')
        def boom():
            raise RuntimeError('boom')

        self._envelope(self.client.get('/boom'), 500, ErrorCode.INTERNAL_ERROR, 'An unexpected internal server error occurred.')

    def test_token_errors_are_401_unauthenticated_with_a_reason(self):
        missing = self._envelope(self.client.get('/api/auth/me'), 401, ErrorCode.UNAUTHENTICATED)
        self.assertEqual(missing['details']['reason'], 'missing')

        invalid = self.client.get('/api/auth/me', headers={'Authorization': 'Bearer a.b.c'})
        self.assertEqual(self._envelope(invalid, 401, ErrorCode.UNAUTHENTICATED)['details']['reason'], 'invalid')

        user = self.create_user(username='owner', password='password', role='FARMER')
        expired_token = create_access_token(identity=str(user.id), expires_delta=timedelta(seconds=-5))
        expired = self.client.get('/api/auth/me', headers={'Authorization': f'Bearer {expired_token}'})
        self.assertEqual(self._envelope(expired, 401, ErrorCode.UNAUTHENTICATED, 'Token has expired')['details']['reason'], 'expired')

        headers = self.get_auth_headers()
        self.client.delete_cookie('access_token_cookie')
        self.client.post('/api/auth/logout', headers=headers)
        revoked = self.client.get('/api/auth/me', headers=headers)
        self.assertEqual(self._envelope(revoked, 401, ErrorCode.UNAUTHENTICATED)['details']['reason'], 'revoked')

    def test_existing_specific_codes_and_extra_fields_are_unchanged(self):
        headers = self.get_auth_headers()
        response = self.client.post('/api/finance/customers', json={'name': 'X'}, headers=headers)
        body = self._envelope(response, 400, ErrorCode.VALIDATION_ERROR, 'name and phone_number are required.')
        self.assertNotIn('details', body)

    def test_a_non_conforming_error_response_fails_loudly_in_tests(self):
        @self.app.route('/ad-hoc')
        def ad_hoc():
            return jsonify({'message': 'nope'}), 400

        with self.assertRaises(ErrorEnvelopeViolation):
            self.client.get('/ad-hoc')
