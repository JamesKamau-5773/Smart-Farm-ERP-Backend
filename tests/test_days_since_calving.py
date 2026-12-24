"""Days since calving and days open count from her last calving, and only an insemination after it ends them."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app import db
from app.models.livestock import Cow
from tests.factories import login_headers
from tests.farm_moments import FARM_DAY, NAIROBI_0130, at_farm_moment
from tests.test_calving_undo import CalvingUndoTestCase


class DaysSinceCalvingTests(CalvingUndoTestCase):
    def days(self, cow=None):
        """(days since calving, days in milk, days open), the same in her record and in the herd list."""
        cow_id = (cow or self.mother).id
        record = self.get(f'/api/animals/{cow_id}')
        row = next(row for row in self.get('/api/herd')['items'] if row['id'] == cow_id)
        keys = ('days_since_calving', 'days_in_milk', 'days_open')
        self.assertEqual([record[key] for key in keys], [row[key] for key in keys])
        return tuple(record[key] for key in keys)

    def test_the_insemination_that_led_to_the_calving_does_not_count(self):
        """Princess: calved 97 days ago from an insemination 280 days before that, and open since."""
        self.insemination(self.mother, 377, status='Pregnant')
        self.mother.pregnancy_status = 'Pregnant'
        db.session.commit()
        self.calve(self.today - timedelta(days=97))
        self.assertEqual(self.days(), (97, 97, 97))

    def test_a_confirmed_insemination_since_then_stops_days_open(self):
        self.calve(self.today - timedelta(days=97))
        self.insemination(self.mother, 37)
        self.assertEqual(self.days(), (97, 97, 97))  # served, not confirmed
        self.patch_cow(self.mother, breeding_status='Pregnant')
        self.assertEqual(self.days(), (97, 97, 60))
        self.patch_cow(self.mother, breeding_status='Open')
        self.assertEqual(self.days(), (97, 97, 97))

    def test_pregnant_from_an_insemination_nobody_recorded(self):
        self.calve(self.today - timedelta(days=97))
        self.patch_cow(self.mother, breeding_status='Pregnant')
        self.assertEqual(self.days(), (97, 97, None))

    def test_a_dry_cow_has_days_since_calving_but_none_in_milk(self):
        self.calve(self.today - timedelta(days=97))
        self.patch_cow(self.mother, milking_status='Dry')
        self.assertEqual(self.days(), (97, None, 97))

    def test_a_cow_that_never_calved_has_none(self):
        self.assertEqual(self.days(), (None, None, None))
        self.insemination(self.mother, 60)
        self.patch_cow(self.mother, breeding_status='Pregnant')
        self.assertEqual(self.days(), (None, None, None))

    def test_an_undone_calving_does_not_count(self):
        first = self.calve(self.today - timedelta(days=400))
        second = self.calve(self.today - timedelta(days=20))
        self.assertEqual(self.days(), (20, 20, 20))
        self.undone(second)
        self.assertEqual(self.days(), (400, 400, 400))
        self.undone(first)
        self.assertEqual(self.days(), (None, None, None))

    def test_an_undone_calving_of_an_older_version_does_not_count(self):
        self.calve(self.today - timedelta(days=400))
        second = self.calve(self.today - timedelta(days=20))
        self.forget_saved_state()
        self.undone(second, milking_status='Lactating')
        self.assertEqual(self.days(), (400, 400, 400))

    def test_today_is_the_day_in_nairobi(self):
        """01:30 on 4 December in Nairobi is still 3 December in UTC."""
        self.mother.last_calving_date = FARM_DAY - timedelta(days=10)
        self.mother.status = 'Lactating'
        db.session.commit()
        with at_farm_moment(NAIROBI_0130):
            self.headers = login_headers(self.client, username='status_farmer', password='password')
            self.assertEqual(self.days(), (10, 10, 10))


class HerdLastUpdatedTests(CalvingUndoTestCase):
    def last_updated(self, query=''):
        return self.get(f'/api/herd{query}')['summary']['last_updated']

    def test_it_is_the_whole_herds_whatever_the_page_or_filter(self):
        newest = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
        self.cow('SECOND', status='Dry')
        archived = self.cow('GONE', is_active=False)
        other = make_other_farms_cow()
        for cow_id, day in ((self.mother.id, newest - timedelta(days=3)), (archived.id, newest),
                            (other.id, newest + timedelta(days=5))):
            Cow.query.filter_by(id=cow_id).update({'updated_at': day})
        Cow.query.filter_by(tag_number='SECOND').update({'updated_at': newest - timedelta(days=9)})
        db.session.commit()
        for query in ('', '?page=2&per_page=1', '?q=SECOND', '?milking_status=Dry', '?q=nothing',
                      '?include_inactive=true'):
            with self.subTest(query):
                seen = datetime.fromisoformat(self.last_updated(query))
                self.assertEqual(seen, newest)

    def test_an_empty_herd_has_none(self):
        Cow.query.delete()
        db.session.commit()
        self.assertIsNone(self.last_updated())


def make_other_farms_cow():
    from tests.factories import make_cow, make_tenant

    cow = make_cow(tenant=make_tenant(name='Other Farm'), tag_number='OTHER')
    db.session.commit()
    return cow
