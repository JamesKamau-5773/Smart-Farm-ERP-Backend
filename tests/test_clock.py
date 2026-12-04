"""The one clock (app/utils/clock.py): farm days follow Africa/Nairobi, and nothing else reads the time."""
import ast
import pathlib
import unittest
from datetime import date, datetime, timezone

import time_machine

from app.utils import clock
from tests.base import BaseTestCase

APP_ROOT = pathlib.Path(__file__).resolve().parent.parent / 'app'
TESTS_ROOT = pathlib.Path(__file__).resolve().parent
CLOCK_MODULE = APP_ROOT / 'utils' / 'clock.py'
FORBIDDEN = {('date', 'today'), ('datetime', 'now'), ('datetime', 'utcnow'), ('datetime', 'today')}
# The database's own clock and calendar: they ignore a frozen clock and follow the database
# session's time zone. clock.local_date_sql gives a timestamp's farm date in SQL.
FORBIDDEN_SQL = {('func', 'current_date'), ('func', 'current_timestamp'), ('func', 'localtimestamp'),
                 ('func', 'now'), ('func', 'date')}

# 01:30 East Africa Time on 24 November is still 23 November in UTC.
EARLY_MORNING_EAT = datetime(2026, 11, 23, 22, 30, tzinfo=timezone.utc)


def _direct_time_calls(path: pathlib.Path):
    """Calls and references such as date.today(), datetime.now(), default=datetime.utcnow,
    including module-qualified forms (datetime.datetime.now) and aliases like date_type.today,
    and the SQL clock (func.now(), db.func.current_date(), func.date(...))."""
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            owner = node.value
            name = owner.id if isinstance(owner, ast.Name) else getattr(owner, 'attr', None)
            if (name, node.attr) in FORBIDDEN | FORBIDDEN_SQL or (name, node.attr) == ('date_type', 'today'):
                yield node.lineno, f'{name}.{node.attr}()'


def _offenders(root: pathlib.Path, *, skip: pathlib.Path):
    return [f'{path.relative_to(root.parent)}:{line} {call}'
            for path in sorted(root.rglob('*.py')) if path != skip
            for line, call in _direct_time_calls(path)]


class NoDirectClockCallsTestCase(unittest.TestCase):

    def test_app_code_reads_the_time_only_through_the_clock_module(self):
        self.assertEqual(_offenders(APP_ROOT, skip=CLOCK_MODULE), [],
                         'Use app.utils.clock (utc_now, farm_now, farm_today, local_date_sql) instead')

    def test_tests_read_the_time_only_through_the_clock_module(self):
        # Frozen clocks (time_machine) move app.utils.clock; the machine's local date and the
        # database's clock don't follow the farm. This file names the forbidden calls itself.
        self.assertEqual(_offenders(TESTS_ROOT, skip=pathlib.Path(__file__).resolve()), [],
                         'Use app.utils.clock (utc_now, farm_today) in tests too')

    def test_only_the_untouched_demo_seed_uses_the_farm_time_alias(self):
        importers = sorted(
            str(path.relative_to(APP_ROOT.parent)) for path in APP_ROOT.rglob('*.py')
            if 'app.utils.farm_time' in path.read_text() and path.name != 'farm_time.py'
        )
        self.assertEqual(importers, ['app/services/demo_seed_service.py'])

    def test_detector_finds_the_forbidden_calls(self):
        import tempfile

        source = ('from datetime import date, datetime\nx = date.today()\ny = datetime.now()\nz = datetime.utcnow()\n'
                  'd = Column(default=datetime.utcnow)\ns = db.func.current_date()\nt = func.date(c)\nu = func.now()\n'
                  'ok = func.date_trunc("month", c)\n')
        with tempfile.NamedTemporaryFile('w', suffix='.py', delete=False) as handle:
            handle.write(source)
        found = [call for _, call in sorted(_direct_time_calls(pathlib.Path(handle.name)))]
        self.assertEqual(found, ['date.today()', 'datetime.now()', 'datetime.utcnow()', 'datetime.utcnow()',
                                 'func.current_date()', 'func.date()', 'func.now()'])


class ClockTestCase(BaseTestCase):

    def test_the_test_database_session_runs_in_utc(self):
        """As production's (Neon) does: a farm day read from the session's clock fails the tests."""
        from sqlalchemy import text

        from app import db
        self.assertEqual(db.session.execute(text('SHOW timezone')).scalar(), 'UTC')

    def test_utc_now_is_aware_utc(self):
        self.assertEqual(clock.utc_now().utcoffset().total_seconds(), 0)

    def test_farm_today_is_the_nairobi_date_not_the_utc_date(self):
        with time_machine.travel(EARLY_MORNING_EAT, tick=False):
            self.assertEqual(clock.utc_now().date(), date(2026, 11, 23))
            self.assertEqual(clock.farm_today(), date(2026, 11, 24))
            self.assertEqual(clock.farm_now().hour, 1)
            self.assertEqual(clock.farm_now().utcoffset().total_seconds(), 3 * 3600)

    def test_farm_date_and_timestamp_round_trip(self):
        with time_machine.travel(EARLY_MORNING_EAT, tick=False):
            stamp = clock.farm_timestamp_for(date(2026, 11, 24))
            self.assertEqual(clock.to_farm_date(stamp), date(2026, 11, 24))
            self.assertEqual(stamp, EARLY_MORNING_EAT)


class FarmDayBoundariesTestCase(BaseTestCase):
    """'Today' on the production summary is the farm's day (00:00-24:00 EAT), not a UTC day."""

    def test_production_summary_counts_the_farm_day(self):
        from datetime import timedelta

        from tests.factories import make_milk_log

        cow = self.create_cow()
        with time_machine.travel(EARLY_MORNING_EAT, tick=False):  # 01:30 EAT
            headers = self.get_auth_headers()  # A token issued at the frozen time.
            for minutes_ago, liters in ((60, 7), (120, 11)):  # 00:30 EAT today, 23:30 EAT yesterday
                make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=liters,
                              recorded_by=self.auth_user.id, timestamp=EARLY_MORNING_EAT - timedelta(minutes=minutes_ago))
            from app import db
            db.session.commit()
            body = self.client.get('/api/production/summary', headers=headers).get_json()
        self.assertEqual(body['production_total_liters'], 7.0)

    def test_farm_day_bounds_are_east_africa_midnights(self):
        start, end = clock.farm_day_bounds(date(2026, 11, 24))
        self.assertEqual(start, datetime(2026, 11, 23, 21, 0, tzinfo=timezone.utc))
        self.assertEqual(end, datetime(2026, 11, 24, 21, 0, tzinfo=timezone.utc))
