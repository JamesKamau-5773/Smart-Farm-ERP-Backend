"""Milk records count on the farm day (Africa/Nairobi) they were taken, at any hour.

Each record below is placed in the hours when the UTC date and the farm date differ, so a
day taken from UTC (or from a UTC database session) would move it to the previous day.
"""
from datetime import date, datetime, timedelta, timezone

from app import db
from app.models.livestock import Cow
from app.models.supply import MilkLog
from app.models.user import Role
from tests.base import BaseTestCase
from tests.farm_moments import FARM_DAY, NAIROBI_0130, NAIROBI_1200, at_farm_moment

EAT = timezone(timedelta(hours=3))


def farm_clock(day: date, hour: int, minute: int = 0) -> datetime:
    """A moment on the farm's wall clock, stored as UTC."""
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=EAT).astimezone(timezone.utc)


class MilkFarmDayTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.recorder = self.create_user(username='recorder', password='password', role=Role.FARM_HAND)
        self.cow = Cow(tenant_id=self.tenant.id, tag_number='COW-NIGHT', date_of_birth=date(2022, 1, 1))
        db.session.add(self.cow)
        db.session.commit()

    def _log(self, litres, session, at):
        db.session.add(MilkLog(tenant_id=self.tenant.id, cow_id=self.cow.id, amount_liters=litres,
                               session=session, timestamp=at, recorded_by=self.recorder.id))
        db.session.commit()

    def _get(self, now, path):
        with at_farm_moment(now):
            headers = self.get_auth_headers(Role.FARMER)   # signed in on the frozen clock
            response = self.client.get(path, headers=headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    # Yesterday's yield and the seven-day average on the animal's page.
    def _assert_recent_yield(self, now):
        yesterday = FARM_DAY - timedelta(days=1)
        self._log(4, 'Morning', farm_clock(yesterday, 1))                       # 22:00 UTC the day before
        self._log(9, 'Evening', farm_clock(yesterday - timedelta(days=1), 23))  # two days ago, not yesterday
        self._log(3, 'Morning', farm_clock(FARM_DAY - timedelta(days=7), 2))    # first day of the seven
        self._log(50, 'Morning', farm_clock(FARM_DAY - timedelta(days=8), 2))   # before the seven days
        payload = self._get(now, f'/api/animals/{self.cow.id}')
        self.assertEqual(payload['yesterday_yield_liters'], 4.0)
        self.assertAlmostEqual(payload['seven_day_average_liters'], round(16 / 3, 2))

    def test_recent_yield_after_midnight_nairobi(self):
        self._assert_recent_yield(NAIROBI_0130)

    def test_recent_yield_at_noon_nairobi(self):
        self._assert_recent_yield(NAIROBI_1200)

    # Daily average and peak in the milk history: one farm day, two records.
    def _assert_daily_average_and_peak(self, now):
        yesterday = FARM_DAY - timedelta(days=1)
        self._log(6, 'Morning', farm_clock(yesterday, 1))
        self._log(4, 'Evening', farm_clock(yesterday, 18))
        summary = self._get(now, f'/api/animals/{self.cow.id}/milk-history')['summary']
        self.assertAlmostEqual(summary['average_yield'], 10.0)
        self.assertAlmostEqual(summary['peak_yield'], 10.0)

    def test_daily_average_and_peak_after_midnight_nairobi(self):
        self._assert_daily_average_and_peak(NAIROBI_0130)

    def test_daily_average_and_peak_at_noon_nairobi(self):
        self._assert_daily_average_and_peak(NAIROBI_1200)

    # One record per cow, session and farm day.
    def _assert_one_record_per_session_and_farm_day(self, now):
        self._log(5, 'Morning', farm_clock(FARM_DAY - timedelta(days=1), 23, 30))   # the evening before
        with at_farm_moment(now):
            headers = self.get_auth_headers(Role.FARMER)
            body = {'cow_id': self.cow.id, 'amount': 7, 'session': 'Morning', 'milking_date': FARM_DAY.isoformat()}
            first = self.client.post('/api/production/yield', headers=headers, json=body)
            second = self.client.post('/api/production/yield', headers=headers, json=body)
        self.assertEqual(first.status_code, 201, first.get_json())
        self.assertEqual(second.status_code, 409, second.get_json())
        self.assertEqual(second.get_json()['existing_log_id'], first.get_json()['id'])

    def test_one_record_per_session_after_midnight_nairobi(self):
        self._assert_one_record_per_session_and_farm_day(NAIROBI_0130)

    def test_one_record_per_session_at_noon_nairobi(self):
        self._assert_one_record_per_session_and_farm_day(NAIROBI_1200)
