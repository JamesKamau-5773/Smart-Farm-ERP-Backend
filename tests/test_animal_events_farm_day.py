"""Breeding, calving and timeline dates are farm days (Africa/Nairobi), at any hour.

A day the user picks is stored as that farm day at the farm's current wall-clock time
(clock.farm_timestamp_for), never as UTC midnight; a day read back from a stored timestamp
comes from clock.to_farm_date, never from .date() on the database session's clock.
"""
from datetime import date, datetime, timedelta, timezone

from app import db
from app.models.livestock import AnimalTimelineEvent, Cow, CowStatus, HeatObservation
from app.models.supply import MilkLog
from app.models.user import Role
from app.services.animal_timeline_service import AnimalTimelineService
from app.services.export_service import AnimalPassportService
from app.utils.clock import to_farm_date
from tests.base import BaseTestCase
from tests.farm_moments import FARM_DAY, NAIROBI_0130, NAIROBI_1200, at_farm_moment

EAT = timezone(timedelta(hours=3))
PICKED_DAY = date(2026, 8, 30)


def on_farm_clock(day: date, moment: datetime) -> datetime:
    """``day`` at ``moment``'s wall-clock time on the farm: what farm_timestamp_for stores."""
    local = moment.astimezone(EAT)
    return datetime(day.year, day.month, day.day, local.hour, local.minute, tzinfo=EAT)


class AnimalEventFarmDayTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.cow = Cow(tenant_id=self.tenant.id, tag_number='COW-NIGHT', name='Night', date_of_birth=date(2021, 1, 1),
                       status=CowStatus.HEIFER, pregnancy_status='Pregnant', due_date=date(2026, 9, 15))
        db.session.add(self.cow)
        db.session.commit()

    def _post(self, now, path, body):
        with at_farm_moment(now):
            if not hasattr(self, 'headers'):
                self.headers = self.get_auth_headers(Role.FARMER)   # signed in on the frozen clock
            response = self.client.post(path, headers=self.headers, json=body)
        self.assertIn(response.status_code, (200, 201), response.get_json())
        return response.get_json()

    # A heat seen now opens the next window 18 days after today's farm day.
    def _assert_heat_window(self, now):
        self._post(now, '/api/v1/breeding/heat-observations',
                   {'cow_id': self.cow.id, 'observed_at': now.isoformat(), 'intensity': 'HIGH'})
        observation = HeatObservation.query.one()
        self.assertEqual(observation.next_window_start, FARM_DAY + timedelta(days=18))
        self.assertEqual(observation.next_window_end, FARM_DAY + timedelta(days=24))

    def test_heat_window_after_midnight_nairobi(self):
        self._assert_heat_window(NAIROBI_0130)

    def test_heat_window_at_noon_nairobi(self):
        self._assert_heat_window(NAIROBI_1200)

    # A calving with no date is today's farm day; one with a picked day is stored on that day.
    def _assert_calving_days(self, now):
        self._post(now, f'/api/animals/{self.cow.id}/calving', {'delivery_outcome': 'Live Birth', 'calf_sex': 'Female', 'calf_tag': 'CALF-NOW'})
        db.session.refresh(self.cow)
        self.assertEqual(self.cow.last_calving_date, FARM_DAY)

        self._post(now, f'/api/animals/{self.cow.id}/calving',
                   {'calving_date': PICKED_DAY.isoformat(), 'delivery_outcome': 'Live Birth', 'calf_sex': 'Male', 'calf_tag': 'CALF-PICKED'})
        db.session.refresh(self.cow)
        self.assertEqual(self.cow.last_calving_date, PICKED_DAY)
        picked = [event for event in AnimalTimelineEvent.query.filter_by(cow_id=self.cow.id, event_type='calving')
                  if to_farm_date(event.event_date) == PICKED_DAY]
        self.assertEqual([event.event_date for event in picked], [on_farm_clock(PICKED_DAY, now)])

    def test_calving_days_after_midnight_nairobi(self):
        self._assert_calving_days(NAIROBI_0130)

    def test_calving_days_at_noon_nairobi(self):
        self._assert_calving_days(NAIROBI_1200)

    # A timeline event dated with a bare day, through the API and through the service.
    def _assert_dated_event(self, now):
        self._post(now, f'/api/animals/{self.cow.id}/events',
                   {'event_type': 'general', 'title': 'Hoof trim', 'event_date': PICKED_DAY.isoformat()})
        with at_farm_moment(now):
            AnimalTimelineService.record_event(tenant_id=self.tenant.id, cow_id=self.cow.id,
                                               event_type='breeding_status_update', title='Insemination unsuccessful',
                                               event_date=PICKED_DAY)
        stored = sorted(event.event_date for event in AnimalTimelineEvent.query.filter_by(cow_id=self.cow.id))
        self.assertEqual(stored, [on_farm_clock(PICKED_DAY, now)] * 2)

    def test_dated_event_after_midnight_nairobi(self):
        self._assert_dated_event(NAIROBI_0130)

    def test_dated_event_at_noon_nairobi(self):
        self._assert_dated_event(NAIROBI_1200)

    # The animal passport prints a record's time on the farm's clock.
    def _assert_passport_time(self, now):
        recorder = self.create_user(username='recorder', password='password', role=Role.FARM_HAND)
        db.session.add(MilkLog(tenant_id=self.tenant.id, cow_id=self.cow.id, amount_liters=7, session='Morning',
                               timestamp=now, recorded_by=recorder.id))
        db.session.commit()
        db.session.expire_all()   # read the timestamp back on the session's clock
        events = AnimalPassportService.build_passport_context(animal_id=self.cow.id, tenant_id=self.tenant.id)['events']
        self.assertEqual([event['date'] for event in events], [now.astimezone(EAT).strftime('%d %b %Y, %H:%M')])

    def test_passport_time_after_midnight_nairobi(self):
        self._assert_passport_time(NAIROBI_0130)

    def test_passport_time_at_noon_nairobi(self):
        self._assert_passport_time(NAIROBI_1200)


class LegacyUtcMidnightEventTestCase(BaseTestCase):
    """Rows stored before this change hold a picked day as UTC midnight. That is 03:00 in Nairobi on
    the same date, so reading them through clock.to_farm_date gives the same farm day: no data
    migration is needed."""

    def test_utc_midnight_rows_read_back_as_the_same_farm_day(self):
        cow = Cow(tenant_id=self.tenant.id, tag_number='COW-OLD', date_of_birth=date(2021, 1, 1))
        db.session.add(cow)
        db.session.flush()
        for day in (PICKED_DAY, date(2026, 1, 1), date(2026, 12, 31)):
            db.session.add(AnimalTimelineEvent(tenant_id=self.tenant.id, cow_id=cow.id, event_type='calving',
                                               title=f'Calved {day}', event_date=datetime(day.year, day.month, day.day,
                                                                                          tzinfo=timezone.utc)))
        db.session.commit()
        db.session.expire_all()   # read back on the database session's clock

        for event in AnimalTimelineEvent.query.filter_by(cow_id=cow.id):
            with self.subTest(event.title):
                self.assertEqual(to_farm_date(event.event_date).isoformat(), event.title.removeprefix('Calved '))
