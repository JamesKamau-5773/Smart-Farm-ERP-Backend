"""Days taken from stored timestamps in reports and the session payload are farm days
(Africa/Nairobi), whatever the database session's time zone."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app import db
from app.models.finance import Customer
from app.models.user import Role
from tests.base import BaseTestCase
from tests.farm_moments import FARM_DAY, NAIROBI_0130, NAIROBI_1200, at_farm_moment


def farm_clock(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone(timedelta(hours=3))).astimezone(timezone.utc)


class NewAccountsFarmDayTestCase(BaseTestCase):
    """Unit economics counts the customers created on the range's farm days."""

    def _assert_counts_farm_days(self, now):
        for index, created_at in enumerate((farm_clock(date(2026, 11, 30), 23, 30),   # the evening before: out
                                            farm_clock(date(2026, 12, 1), 1, 30),     # 22:30 UTC on 30 Nov: in
                                            farm_clock(date(2026, 12, 2), 12))):      # in
            db.session.add(Customer(tenant_id=self.tenant.id, name=f'Customer {index}', phone_number=f'25470000010{index}',
                                    agreed_rate_per_liter=Decimal('60.00'), account_balance=Decimal('0.00'),
                                    created_at=created_at))
        db.session.commit()
        with at_farm_moment(now):
            headers = self.get_auth_headers(Role.FARMER)
            response = self.client.get('/api/reports/dairy-unit-economics?start_date=2026-12-01&end_date=2026-12-04',
                                       headers=headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['inputs']['new_customers_acquired'], 2)

    def test_after_midnight_nairobi(self):
        self._assert_counts_farm_days(NAIROBI_0130)

    def test_at_noon_nairobi(self):
        self._assert_counts_farm_days(NAIROBI_1200)


class MemberSinceFarmDayTestCase(BaseTestCase):
    """A user who joins now is a member since today's farm day."""

    def _assert_member_since_today(self, now):
        with at_farm_moment(now):
            headers = self.get_auth_headers(Role.FARMER)   # the user is created on the frozen clock
            response = self.client.get('/api/auth/me', headers=headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['member_since'], FARM_DAY.isoformat())

    def test_after_midnight_nairobi(self):
        self._assert_member_since_today(NAIROBI_0130)

    def test_at_noon_nairobi(self):
        self._assert_member_since_today(NAIROBI_1200)
