"""BR-035: the farm's day comes from the backend (clock.py, Africa/Nairobi), in every session payload
and next to the milk list rows it labels."""
from datetime import datetime, timezone

import time_machine

from app.models.user import Role
from tests.base import BaseTestCase

# 21:30 UTC on 25 November is 00:30 on 26 November in Nairobi: the farm's day has already turned.
AFTER_FARM_MIDNIGHT = datetime(2026, 11, 25, 21, 30, tzinfo=timezone.utc)


class FarmTodayTestCase(BaseTestCase):

    def test_me_login_and_milk_list_send_the_farm_day(self):
        with time_machine.travel(AFTER_FARM_MIDNIGHT, tick=False):
            headers = self.get_auth_headers(Role.FARMER)
            me = self.client.get('/api/auth/me', headers=headers).get_json()
            login = self.client.post('/api/auth/login', json={'username': self.auth_user.username, 'password': 'password'})
            milk = self.client.get('/api/production/yield', headers=headers).get_json()
        self.assertEqual((me['farm_today'], me['farm_timezone']), ('2026-11-26', 'Africa/Nairobi'))
        self.assertEqual((login.get_json()['farm_today'], login.get_json()['farm_timezone']), ('2026-11-26', 'Africa/Nairobi'))
        self.assertEqual(milk['meta']['farm_today'], '2026-11-26')

    def test_the_day_is_read_per_response_not_kept_in_the_session(self):
        # Signed in at 23:55 on the 25th (farm time); asked again ten minutes later, after midnight.
        with time_machine.travel(datetime(2026, 11, 25, 20, 55, tzinfo=timezone.utc), tick=False):
            headers = self.get_auth_headers(Role.FARMER)
            self.assertEqual(self.client.get('/api/auth/me', headers=headers).get_json()['farm_today'], '2026-11-25')
        with time_machine.travel(datetime(2026, 11, 25, 21, 5, tzinfo=timezone.utc), tick=False):
            self.assertEqual(self.client.get('/api/auth/me', headers=headers).get_json()['farm_today'], '2026-11-26')
