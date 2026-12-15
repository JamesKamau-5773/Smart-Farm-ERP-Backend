"""Database errors reach the log without the values that caused them (hide_parameters, config.py)."""
import logging

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app import db
from tests.auth_helpers import AuthFlowMixin
from tests.base import BaseTestCase
from tests.log_helpers import logged_text

PHONE = '+254798765432'
EMAIL = 'db.params.case@example.test'


class DatabaseErrorsHideParametersTestCase(AuthFlowMixin, BaseTestCase):
    def test_an_integrity_error_logs_no_phone_or_email(self):
        self.make_user(username='first', phone=PHONE, email=EMAIL)

        @self.app.route('/api/test-duplicate-contact', methods=['POST'])
        def duplicate_contact():
            try:
                self.make_user(username='second', phone=PHONE, email=EMAIL)
            except IntegrityError as error:
                db.session.rollback()
                # The app's own pattern (e.g. app/api/herdsman.py): str(e) in the message.
                current_app.logger.error(f'Failed to save: {str(error)}')
                raise

        with self.assertLogs(level=logging.DEBUG) as captured:
            response = self.client.post('/api/test-duplicate-contact')

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['code'], 'INTERNAL_ERROR')
        text = logged_text(captured.records)
        self.assertIn('unhandled error', text)  # the global handler logged the traceback
        self.assertIn('hide_parameters', text)
        for value in (PHONE, PHONE[4:], EMAIL, EMAIL.split('@')[0]):
            self.assertNotIn(value, text)
