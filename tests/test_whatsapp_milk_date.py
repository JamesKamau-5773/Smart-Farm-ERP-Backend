"""WhatsApp milk belongs to the Nairobi day the farmer sent the litres, not the day of Confirm."""
from __future__ import annotations

import hashlib
import hmac
from datetime import date, datetime, timezone
from unittest import mock

from app import db
from app.models.messaging import ChatSession, ChatStep
from app.models.supply import MilkLog
from app.models.user import Role
from app.utils.clock import to_farm_date
from tests.base import BaseTestCase
from tests.factories import make_cow
from tests.farm_moments import at_farm_moment
from tests.test_whatsapp_webhook import _whatsapp_payload

SEND = 'app.services.whatsapp_message_service.send_message'


def nairobi(day: int, hour: int, minute: int) -> datetime:
    """A time in December 2026 on the farm's wall clock (UTC+3)."""
    return datetime.fromisoformat(f'2026-12-{day:02d}T{hour:02d}:{minute:02d}:00+03:00').astimezone(timezone.utc)


class WhatsAppMilkDateTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.app.config['WHATSAPP_APP_SECRET'] = 'test-app-secret'
        self.phone = '254712345678'
        self.create_user(username='farmhand', password='pass', role=Role.FARM_HAND).phone_number = self.phone
        self.animal = make_cow(tenant=self.tenant, tag_number='C-1', status='Lactating')
        db.session.commit()
        self.sent = 0

    @staticmethod
    def _signed_headers(body):
        signature = hmac.new(b'test-app-secret', body, hashlib.sha256).hexdigest()
        return {'X-Hub-Signature-256': f'sha256={signature}', 'Content-Type': 'application/json'}

    def send(self, text, sent_at, arrives_at=None, timestamped=True):
        """One message through the webhook; returns the bot's reply."""
        self.sent += 1
        body = _whatsapp_payload(self.phone, message_id=f'm-{self.sent}', text=text,
                                 sent_at=sent_at if timestamped else None)
        with at_farm_moment(arrives_at or sent_at), mock.patch(SEND) as outbound:
            response = self.client.post('/api/whatsapp/webhook', data=body, headers=self._signed_headers(body))
        self.assertEqual(response.status_code, 200)
        reply = outbound.call_args.args[1]
        return reply['text']['body'] if reply['type'] == 'text' else reply['interactive']['body']['text']

    def choose_cow_and_session(self, at):
        for text in ('log_milk', 'C-1', 'shift_evening'):
            self.send(text, at)

    def saved_days(self):
        db.session.expire_all()
        return [to_farm_date(log.timestamp) for log in MilkLog.query.order_by(MilkLog.id)]

    def test_sent_at_2350_and_confirmed_after_midnight(self):
        self.choose_cow_and_session(nairobi(16, 23, 48))
        question = self.send('12.5', nairobi(16, 23, 50))
        self.assertIn('16 Dec 2026', question)
        answer = self.send('confirm_yes', nairobi(17, 0, 5))
        self.assertIn('Logged 12.5L', answer)
        self.assertIn('16 Dec 2026', answer)
        self.assertEqual(self.saved_days(), [date(2026, 12, 16)])

    def test_the_litres_decide_not_the_start_of_the_chat(self):
        self.choose_cow_and_session(nairobi(16, 23, 50))
        self.assertIn('17 Dec 2026', self.send('12.5', nairobi(17, 0, 1)))
        self.send('confirm_yes', nairobi(17, 0, 2))
        self.assertEqual(self.saved_days(), [date(2026, 12, 17)])

    def test_a_message_delivered_late_keeps_the_day_it_was_sent(self):
        self.choose_cow_and_session(nairobi(16, 23, 48))
        self.assertIn('16 Dec 2026', self.send('12.5', nairobi(16, 23, 50), arrives_at=nairobi(17, 6, 0)))
        self.send('confirm_yes', nairobi(17, 6, 1))
        self.assertEqual(self.saved_days(), [date(2026, 12, 16)])

    def test_the_day_is_nairobis_not_utcs(self):
        """01:30 on the 17th in Nairobi is 22:30 on the 16th in UTC."""
        self.choose_cow_and_session(nairobi(17, 1, 29))
        self.assertIn('17 Dec 2026', self.send('12.5', nairobi(17, 1, 30)))
        self.send('confirm_yes', nairobi(17, 1, 31))
        self.assertEqual(self.saved_days(), [date(2026, 12, 17)])

    def test_without_a_sent_time_it_is_the_day_the_litres_arrived(self):
        self.choose_cow_and_session(nairobi(16, 23, 48))
        self.assertIn('16 Dec 2026', self.send('12.5', nairobi(16, 23, 50), timestamped=False))
        self.send('confirm_yes', nairobi(17, 0, 5), timestamped=False)
        self.assertEqual(self.saved_days(), [date(2026, 12, 16)])

    def test_a_chat_waiting_from_an_older_version_starts_again(self):
        """It never saved the day, and Confirm must not decide it."""
        self.send('menu', nairobi(16, 23, 50))
        chat = ChatSession.query.one()
        chat.current_step = ChatStep.AWAITING_CONFIRM
        chat.payload_context = {'cow_id': self.animal.id, 'tag_number': 'C-1', 'session': 'Evening', 'amount': 5}
        db.session.commit()
        self.assertIn('start again', self.send('confirm_yes', nairobi(17, 0, 5)))
        self.assertEqual(self.saved_days(), [])
