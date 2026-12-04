"""BR-047: the verify answer names the verifier and carries its cow-day's status after the verify."""
from datetime import datetime, timezone

from app import db
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_milk_log

DAY = '2026-11-24'


def _at(hour: int):
    """A UTC time on 24 November; 03:00 UTC is 06:00 on the farm (Nairobi)."""
    return datetime(2026, 11, 24, hour, 10, tzinfo=timezone.utc)


class VerifyAnswerTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.auth_user.name = 'Wanjiru Kamau'
        self.cow = self.create_cow(tag_number='A-1', name='Upendo')
        self.morning = self._log(3)
        self.evening = self._log(14, session_name='Evening')
        db.session.commit()

    def _log(self, hour, **fields):
        return make_milk_log(tenant=self.tenant, cow_id=self.cow.id, amount_liters=6, timestamp=_at(hour),
                             recorded_by=self.auth_user.id, **fields)

    def _verify(self, log_id, headers=None):
        response = self.client.patch(f'/api/production/yield/{log_id}/verify', headers=headers or self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def _daily_status(self):
        response = self.client.get('/api/production/yield/daily', headers=self.headers,
                                   query_string={'date_from': DAY, 'date_to': DAY})
        return response.get_json()['items'][0]['status']

    def test_answer_names_the_verifier(self):
        body = self._verify(self.morning.id)
        self.assertEqual(body['verified_by_name'], 'Wanjiru Kamau')
        self.assertEqual((body['status'], body['cow_tag']), ('VERIFIED', 'A-1'))

    def test_a_verifier_without_a_real_name_is_null(self):
        self.auth_user.name = '+254700000001'
        db.session.commit()
        self.assertIsNone(self._verify(self.morning.id)['verified_by_name'])

    def test_day_status_stays_recorded_while_another_session_is_unverified(self):
        body = self._verify(self.morning.id)
        self.assertEqual(body['day_status'], 'RECORDED')
        self.assertEqual(body['day_status'], self._daily_status())

    def test_day_status_is_verified_once_every_session_is(self):
        self._verify(self.morning.id)
        body = self._verify(self.evening.id)
        self.assertEqual(body['day_status'], 'VERIFIED')
        self.assertEqual(body['day_status'], self._daily_status())

    def test_day_status_is_the_most_serious_session(self):
        self._log(9, session_name='Midday', anomaly_flag=True)
        db.session.commit()
        body = self._verify(self.morning.id)
        self.assertEqual(body['day_status'], 'FLAGGED')
        self.assertEqual(body['day_status'], self._daily_status())

    def test_verifying_again_answers_the_same(self):
        first = self._verify(self.morning.id)
        again = self._verify(self.morning.id)
        self.assertEqual((again['verified_by_name'], again['day_status'], again['verified_at']),
                         (first['verified_by_name'], first['day_status'], first['verified_at']))

    def test_lists_carry_the_verifier_name(self):
        self._verify(self.morning.id)
        response = self.client.get('/api/production/yield', headers=self.headers,
                                   query_string={'date_from': DAY, 'date_to': DAY})
        names = {row['id']: row['verified_by_name'] for row in response.get_json()['items']}
        self.assertEqual(names, {self.morning.id: 'Wanjiru Kamau', self.evening.id: None})
