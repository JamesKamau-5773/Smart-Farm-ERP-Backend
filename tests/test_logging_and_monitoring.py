"""One logger (JSON lines with a request id), one masking helper, optional PII-scrubbed Sentry."""
import io
import json
import logging
import unittest

from app.utils.logging_setup import REQUEST_ID_HEADER, JsonFormatter
from app.utils.masking import mask_email, mask_name, mask_phone, redact_db_error_detail
from app.utils.monitoring import init_monitoring, scrub_event
from tests.base import BaseTestCase


class MaskingTestCase(unittest.TestCase):

    def test_phone_numbers_keep_country_code_and_last_three_digits(self):
        for raw in ('0712345678', '+254712345678', '254712345678', '0112 345 678'):
            masked = mask_phone(raw)
            self.assertTrue(masked.startswith('+254'), raw)
            self.assertNotIn('12345', masked, raw)
        self.assertEqual(mask_phone('0712345678'), '+254*****678')
        self.assertEqual(mask_phone(''), '')
        self.assertEqual(mask_phone('12'), '*****')

    def test_email_and_name(self):
        self.assertEqual(mask_email('jane.kamau@example.com'), 'j***@example.com')
        self.assertEqual(mask_email('not-an-email'), '*****')
        self.assertEqual(mask_name('Jane Wanjiku Kamau'), 'J*** W*** K***')

    def test_database_error_detail_is_redacted(self):
        unique = ('duplicate key value violates unique constraint "users_phone_number_key"\n'
                  'DETAIL:  Key (phone_number)=(+254700000001) already exists.\n[SQL: INSERT INTO users ...]')
        self.assertEqual(
            redact_db_error_detail(unique),
            'duplicate key value violates unique constraint "users_phone_number_key"\n'
            'DETAIL:  <redacted>\n[SQL: INSERT INTO users ...]',
        )
        # A value with a line break in it is redacted whole, up to the next part of the error.
        failing_row = ('null value in column "role"\nDETAIL:  Failing row contains (7, a note\n'
                       'on two lines, +254700000001).\n\nThe above exception was the direct cause')
        redacted = redact_db_error_detail(failing_row)
        self.assertNotIn('254700000001', redacted)
        self.assertNotIn('a note', redacted)
        self.assertIn('The above exception was the direct cause', redacted)
        self.assertEqual(redact_db_error_detail('no detail here'), 'no detail here')


class StructuredLoggingTestCase(BaseTestCase):

    def _capture(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        from app.utils.logging_setup import _RequestIdFilter

        handler.addFilter(_RequestIdFilter())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        return stream

    def test_every_response_carries_a_request_id_and_log_lines_include_it(self):
        stream = self._capture()

        @self.app.route('/log-probe')
        def log_probe():
            logging.getLogger('app.test').info('probe hit', extra={'event': 'probe'})
            return 'ok'

        response = self.client.get('/log-probe', headers={REQUEST_ID_HEADER: 'support-ticket-12345'})
        self.assertEqual(response.headers[REQUEST_ID_HEADER], 'support-ticket-12345')
        lines = [json.loads(line) for line in stream.getvalue().splitlines() if 'probe hit' in line]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['request_id'], 'support-ticket-12345')
        self.assertEqual(lines[0]['event'], 'probe')
        self.assertEqual(lines[0]['level'], 'INFO')

    def test_unsafe_incoming_request_ids_are_replaced(self):
        for unsafe in ('<script>alert(1)</script>', 'has spaces in it', 'x' * 200):
            response = self.client.get('/health', headers={REQUEST_ID_HEADER: unsafe})
            request_id = response.headers[REQUEST_ID_HEADER]
            self.assertNotEqual(request_id, unsafe)
            self.assertRegex(request_id, r'^[0-9a-f]{32}$')

    def test_unhandled_errors_are_logged_without_the_request_body(self):
        stream = self._capture()
        self.app.testing = False

        @self.app.route('/explode', methods=['POST'])
        def explode():
            raise RuntimeError('kaboom')

        response = self.client.post('/explode', json={'password': 'Secret-Password-1', 'phone_number': '0712345678'})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['code'], 'INTERNAL_ERROR')
        output = stream.getvalue()
        self.assertIn('kaboom', output)
        self.assertNotIn('Secret-Password-1', output)
        self.assertNotIn('0712345678', output)


class MonitoringTestCase(BaseTestCase):

    def test_sentry_is_off_without_a_dsn(self):
        self.assertFalse(init_monitoring(self.app))

    def test_events_are_scrubbed_of_personal_data(self):
        event = {
            'request': {
                'data': {'password': 'x'}, 'cookies': {'access_token_cookie': 'jwt'},
                'query_string': 'phone=0712345678',
                'headers': {'Authorization': 'Bearer jwt', 'User-Agent': 'Maziwa/1.0'},
            },
            'user': {'id': 42, 'email': 'jane@example.com', 'username': 'jane'},
            'breadcrumbs': {'values': [{'category': 'log', 'message': 'Sent to 0712345678', 'data': {'x': 1}}]},
        }
        scrubbed = scrub_event(event)
        self.assertNotIn('data', scrubbed['request'])
        self.assertNotIn('cookies', scrubbed['request'])
        self.assertNotIn('query_string', scrubbed['request'])
        self.assertEqual(scrubbed['request']['headers']['Authorization'], '[scrubbed]')
        self.assertEqual(scrubbed['request']['headers']['User-Agent'], 'Maziwa/1.0')
        self.assertEqual(scrubbed['user'], {'id': 42})
        self.assertNotIn('message', scrubbed['breadcrumbs']['values'][0])

    def test_the_mpesa_callback_token_is_scrubbed_from_urls(self):
        event = {'request': {'url': 'https://api.example.test/api/subscription/mpesa/callback/secret-token'}}
        self.assertEqual(scrub_event(event)['request']['url'],
                         'https://api.example.test/api/subscription/mpesa/callback/[scrubbed]')


class NoPrintTestCase(unittest.TestCase):

    def test_app_code_logs_instead_of_printing(self):
        import ast
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent
        offenders = []
        for path in sorted((root / 'app').rglob('*.py')):
            if path.name == 'cli.py':  # command output for the operator, through click.echo
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                called = getattr(node, 'func', None)
                if isinstance(node, ast.Call) and (getattr(called, 'id', None) == 'print'
                                                   or getattr(called, 'attr', None) == 'print_exc'):
                    offenders.append(f'{path.relative_to(root)}:{node.lineno}')
        self.assertEqual(offenders, [])


class WhatsAppLogMaskingTestCase(BaseTestCase):

    def test_send_failures_never_log_the_full_number(self):
        from unittest import mock

        import requests

        from app.services import whatsapp_message_service

        self.app.config.update(WHATSAPP_DRY_RUN=False, WHATSAPP_ACCESS_TOKEN='token', WHATSAPP_PHONE_NUMBER_ID='123')
        with mock.patch.object(whatsapp_message_service.requests, 'post', side_effect=requests.exceptions.ConnectionError('down')), \
                self.assertLogs(self.app.logger, level='ERROR') as logs:
            whatsapp_message_service.send_message('254712345678', {'type': 'text', 'text': {'body': 'hi'}})
        output = '\n'.join(logs.output)
        self.assertIn('+254*****678', output)
        self.assertNotIn('254712345678', output)
