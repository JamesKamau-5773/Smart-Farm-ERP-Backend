"""The two farm-clock moments every farm-day test runs at.

01:30 Nairobi is 22:30 UTC the day before: the hours when the UTC date and the farm date differ.
12:00 Nairobi is the control, when both dates agree. Both moments fall on FARM_DAY.

Usage: one test method per moment, each calling a shared assertion with the moment, e.g.

    def test_after_midnight_nairobi(self):
        self._assert_on_farm_day(NAIROBI_0130)

    def test_at_noon_nairobi(self):
        self._assert_on_farm_day(NAIROBI_1200)

and inside it ``with at_farm_moment(moment):`` around the code that reads the clock.
"""
from datetime import date, datetime, timezone

import time_machine

NAIROBI_0130 = datetime(2026, 12, 3, 22, 30, tzinfo=timezone.utc)
NAIROBI_1200 = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
FARM_DAY = date(2026, 12, 4)


def at_farm_moment(moment: datetime):
    """Freezes every clock, app.utils.clock's included, at ``moment``."""
    return time_machine.travel(moment, tick=False)
