"""Error responses never carry exception text, SQL, file paths or stack traces (they go to the log)."""
import ast
import io
import json
import logging
import pathlib
import unittest
from datetime import date
from unittest import mock

from app import db
from app.models.enums import CowStatus
from app.models.livestock import Cow
from app.models.user import Role
from app.utils.api_errors import INTERNAL_ERROR_MESSAGE
from app.utils.logging_setup import JsonFormatter, _RequestIdFilter
from tests.base import BaseTestCase

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
# What an internal failure might say: SQL, a parameter that looks like a secret, a file path.
INTERNAL = ('(psycopg.errors.UniqueViolation) INSERT INTO users (password_hash) VALUES '
            "('tok-9f8e7d6c') File \"/opt/render/project/src/app/services/x.py\", line 42")
LEAK_MARKERS = ('psycopg', 'INSERT INTO', 'tok-9f8e7d6c', '/opt/render', '.py', 'Traceback')


class NoInternalDetailsTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.log = io.StringIO()
        handler = logging.StreamHandler(self.log)
        handler.setFormatter(JsonFormatter())
        handler.addFilter(_RequestIdFilter())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

    def _assert_generic_500(self, response):
        self.assertEqual(response.status_code, 500)
        body = response.get_json()
        self.assertEqual(body, {'code': 'INTERNAL_ERROR', 'error': INTERNAL_ERROR_MESSAGE})
        text = response.get_data(as_text=True)
        for marker in LEAK_MARKERS:
            self.assertNotIn(marker, text)
        # The details are in the log, on a line carrying this request's id.
        request_id = response.headers['X-Request-ID']
        logged = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertTrue(any(entry.get('request_id') == request_id and 'tok-9f8e7d6c' in entry.get('exc', '')
                            for entry in logged), logged)

    def test_calving_failure(self):
        cow = Cow(tenant_id=self.tenant.id, tag_number='MOTHER001', name='Daisy', date_of_birth=date(2021, 1, 1),
                  status=CowStatus.HEIFER, pregnancy_status='Pregnant')
        db.session.add(cow)
        db.session.commit()
        headers = self.get_auth_headers(Role.FARMER)
        with mock.patch('app.services.milking_status_service.LactationCycle', side_effect=RuntimeError(INTERNAL)):
            response = self.client.post(f'/api/animals/{cow.id}/calving', headers=headers,
                                        json={'calving_date': '2026-09-12', 'delivery_outcome': 'Live Birth', 'calf_sex': 'Female'})
        self._assert_generic_500(response)

    def test_insemination_with_expense_failure(self):
        headers = self.get_auth_headers(Role.FARMER)
        with mock.patch('app.api.operations.BreedingAccountingService.create_with_expense',
                        side_effect=RuntimeError(INTERNAL)):
            response = self.client.post('/api/operations/breeding-logs', headers=headers, json={'cow_id': 1})
        self._assert_generic_500(response)

    def test_session_issue_failure(self):
        self.create_user(username='owner', password='password', role=Role.FARMER)
        with mock.patch('app.services.auth_service.AuthService._issue_token_and_payload',
                        side_effect=ValueError(INTERNAL)):
            response = self.client.post('/api/auth/login', json={'username': 'owner', 'password': 'password'})
        self._assert_generic_500(response)

    def test_unhandled_exception_in_any_route(self):
        self.app.testing = False

        @self.app.route('/api/leaky')
        def leaky():
            raise RuntimeError(INTERNAL)

        self._assert_generic_500(self.client.get('/api/leaky'))


class ValidationMessagesTestCase(BaseTestCase):
    """400s say what is wrong in our words, never with Python's own error text."""

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)

    def _error(self, response):
        self.assertEqual(response.status_code, 400, response.get_json())
        return response.get_json()['error']

    def test_buyer_numbers(self):
        self.assertEqual(self._error(self.client.post('/api/buyers', headers=self.headers,
                                                      json={'name': 'A', 'rate_per_liter': 'abc'})),
                         'agreed_rate_per_liter must be a positive number.')
        self.assertEqual(self._error(self.client.post('/api/buyers', headers=self.headers,
                                                      json={'name': 'B', 'rate_per_liter': 50, 'opening_balance': 'abc'})),
                         'opening_balance must be a number of 0 or more.')
        buyer = self.client.post('/api/buyers', headers=self.headers, json={'name': 'C', 'rate_per_liter': 50}).get_json()
        self.assertEqual(self._error(self.client.patch(f"/api/buyers/{buyer['id']}", headers=self.headers,
                                                       json={'rate_per_liter': 'abc'})),
                         'agreed_rate_per_liter must be a positive number.')

    def test_routine_plan_keeps_its_own_messages_and_hides_pythons(self):
        post = lambda body: self.client.post('/api/routine/plans', headers=self.headers, json=body)  # noqa: E731
        self.assertEqual(self._error(post([{'start_time': '06:00:00', 'end_time': '07:00:00'}])),
                         "Invalid data format: Missing 'title' for task at index 0.")
        self.assertEqual(self._error(post([{'title': 'Milking', 'start_time': '25:00', 'end_time': '07:00:00'}])),
                         "Invalid data format: start_time for task 'Milking' must be in 'HH:MM:SS' format.")


def _handler_variables(tree):
    """(node, names bound by the except clauses around it)."""
    for handler in ast.walk(tree):
        if isinstance(handler, ast.ExceptHandler) and handler.name:
            for node in ast.walk(handler):
                yield node, handler.name


def _mentions(node, name):
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


class StaticTestCase(unittest.TestCase):

    def test_no_5xx_message_is_built_from_an_exception(self):
        offenders = []
        for path in sorted((REPO_ROOT / 'app').rglob('*.py')):
            for node, name in _handler_variables(ast.parse(path.read_text())):
                if not (isinstance(node, ast.Call) and len(node.args) >= 2):
                    continue
                func = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
                if func not in ('error_response', 'error_body', 'ApiError', 'AuthError'):
                    continue
                status = next((k.value for k in node.keywords if k.arg == 'status'), node.args[2] if len(node.args) > 2 else None)
                parent_status = getattr(status, 'value', None)
                is_5xx = isinstance(parent_status, int) and parent_status >= 500
                if is_5xx and _mentions(node.args[1], name):
                    offenders.append(f'{path.relative_to(REPO_ROOT)}:{node.lineno}')
        self.assertEqual(offenders, [], 'A 500 carries INTERNAL_ERROR_MESSAGE; log the exception instead')

    def test_calving_500_body_is_generic(self):
        source = (REPO_ROOT / 'app/services/calving_service.py').read_text()
        self.assertNotIn('Failed to record calving event: {', source)

    # Reviewed: the caught exception only ever carries our own message, so passing it on is safe.
    REVIEWED_WRAPS = {
        # FeedFrequencyHelper.calculate_milking_schedule raises its own texts.
        ('app/services/animal_yield_target_service.py', "raise ValueError(f'Feed calculation failed: {str(e)}')"),
        # BreedingService._parse_sire_pta_scores / _parse_service_fee raise their own texts.
        ('app/services/breeding_accounting_service.py', 'raise ValueError(str(exc)) from exc'),
        # normalize_tenant_type raises its own text.
        ('app/services/social_login_service.py', "raise AuthError('VALIDATION_ERROR', str(error), fields={'tenant_type': 'invalid'})"),
        # validate_receipt_upload raises its own texts.
        ('app/services/transaction_attachment_service.py', "raise ApiError('VALIDATION_ERROR', str(exc))"),
        # validate_certificate_upload, _parse_sire_pta_scores and _parse_service_fee raise their own texts.
        ('app/services/breeding_service.py', 'raise ApiError(ErrorCode.VALIDATION_ERROR, str(exc), 400)'),
        # EmployeeStatusPolicy.normalize, HRService._parse_date and _parse_int raise their own texts.
        ('app/services/hr_service.py', 'raise ApiError(ErrorCode.VALIDATION_ERROR, str(exc), 400)'),
    }

    def test_validation_errors_never_wrap_pythons_error_text(self):
        # `raise ValueError(f'... {e}')` inside `except ... as e` is how Python's text reached 400s.
        offenders = set()
        for path in sorted((REPO_ROOT / 'app').rglob('*.py')):
            source = path.read_text()
            for node, name in _handler_variables(ast.parse(source)):
                if (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
                        and getattr(node.exc.func, 'id', None) in ('ValueError', 'ApiError', 'AuthError')
                        and any(_mentions(arg, name) for arg in node.exc.args)):
                    offenders.add((str(path.relative_to(REPO_ROOT)), ast.get_source_segment(source, node)))
        self.assertEqual(offenders - self.REVIEWED_WRAPS, set(), 'Raise our own message, not the exception text')
        self.assertEqual(self.REVIEWED_WRAPS - offenders, set(), 'Remove reviewed entries that no longer exist')
