"""The WhatsApp bot refuses farm writes on a READ_ONLY farm with a short renew message in English
and Kiswahili; reads and the menu still work."""
import hashlib
import hmac
import unittest.mock as mock
from datetime import timedelta

from app import db
from app.models.messaging import ChatFlow, ChatSession, ChatStep
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.supply import MilkLog
from app.models.user import Role
from app.services.whatsapp_command_router import SUBSCRIPTION_NOT_STARTED_REPLY, SUBSCRIPTION_READ_ONLY_REPLY
from app.utils.clock import farm_today
from tests.factories import make_cow
from tests.base import BaseTestCase
from tests.test_whatsapp_webhook import _whatsapp_payload

SEND = 'app.services.whatsapp_message_service.send_message'


class WhatsAppReadOnlyTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.app.config['WHATSAPP_APP_SECRET'] = 'test-app-secret'
        self.phone = '254712345678'
        user = self.create_user(username='farmhand', password='pass', role=Role.FARM_HAND)
        user.phone_number = self.phone
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)
        db.session.add(SubscriptionLedgerEntry(tenant_id=self.tenant_id, kind=LedgerKind.TRIAL_GRANT, days=0))
        db.session.commit()

    def _signed_headers(self, body):
        signature = hmac.new(b'test-app-secret', body, hashlib.sha256).hexdigest()
        return {'X-Hub-Signature-256': f'sha256={signature}', 'Content-Type': 'application/json'}

    def _send(self, text, message_id):
        body = _whatsapp_payload(self.phone, message_id=message_id, text=text)
        response = self.client.post('/api/whatsapp/webhook', data=body, headers=self._signed_headers(body))
        self.assertEqual(response.status_code, 200)

    def _reply_text(self, mock_send):
        return mock_send.call_args.args[1].get('text', {}).get('body')

    @mock.patch(SEND)
    def test_logging_milk_is_refused_in_both_languages(self, mock_send):
        self._send('log_milk', 'm-10')
        reply = self._reply_text(mock_send)
        self.assertEqual(reply, SUBSCRIPTION_READ_ONLY_REPLY)
        self.assertIn('Renew', reply)
        self.assertIn('Usajili', reply)

    @mock.patch(SEND)
    def test_a_flow_started_before_read_only_cannot_be_confirmed(self, mock_send):
        cow = make_cow(tenant=self.tenant, tag_number='C-1')
        self._send('menu', 'm-20')
        chat = ChatSession.query.one()
        chat.current_flow = ChatFlow.LOG_MILK
        chat.current_step = ChatStep.AWAITING_CONFIRM
        chat.payload_context = {'cow_id': cow.id, 'tag_number': 'C-1', 'session': 'Morning', 'amount': 5}
        db.session.commit()

        self._send('confirm_yes', 'm-21')
        self.assertEqual(self._reply_text(mock_send), SUBSCRIPTION_READ_ONLY_REPLY)
        self.assertEqual(MilkLog.query.count(), 0)
        self.assertEqual(db.session.get(ChatSession, chat.id).current_step, ChatStep.MAIN_MENU)

    @mock.patch(SEND)
    def test_menu_and_herd_view_still_work(self, mock_send):
        self._send('menu', 'm-30')
        self.assertEqual(mock_send.call_args.args[1].get('type'), 'interactive')
        self._send('view_herd', 'm-31')
        self.assertNotEqual(self._reply_text(mock_send), SUBSCRIPTION_READ_ONLY_REPLY)

    @mock.patch(SEND)
    def test_herd_view_shows_both_statuses(self, mock_send):
        make_cow(tenant=self.tenant, tag_number='C-1', status='Lactating', pregnancy_status='Pregnant')
        make_cow(tenant=self.tenant, tag_number='C-2', status='Pregnant', pregnancy_status='Open')
        db.session.commit()
        self._send('view_herd', 'm-32')
        reply = self._reply_text(mock_send)
        self.assertIn('- C-1: milking Lactating, breeding Pregnant', reply)
        self.assertIn('- C-2: milking not confirmed, breeding Open', reply)

    @mock.patch(SEND)
    def test_writes_work_again_without_a_launch_date(self, mock_send):
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = None
        self._send('log_milk', 'm-40')
        self.assertNotEqual(self._reply_text(mock_send), SUBSCRIPTION_READ_ONLY_REPLY)

    @mock.patch(SEND)
    def test_a_farm_whose_trial_has_not_started_is_refused_in_both_languages(self, mock_send):
        SubscriptionLedgerEntry.query.filter_by(tenant_id=self.tenant_id).delete()   # owner not verified yet
        db.session.commit()
        self._send('log_milk', 'm-50')
        reply = self._reply_text(mock_send)
        self.assertEqual(reply, SUBSCRIPTION_NOT_STARTED_REPLY)
        self.assertIn('verifies', reply)
        self.assertIn('thibitisha', reply)
