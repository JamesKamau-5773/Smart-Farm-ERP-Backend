"""BR-048: GET /api/production/yield/daily?view=slim sends a slim session entry; the default is unchanged."""
from datetime import date, datetime, timezone

from app import db
from app.models.hr import Employee
from app.models.user import Role
from app.services.milk_lists import SLIM_SESSION_FIELDS
from tests.base import BaseTestCase
from tests.factories import make_milk_log

DAY = '2026-11-24'
SLIM_FIELDS = {'id', 'litres', 'record_count', 'status', 'timestamp', 'milker_id', 'milker_name', 'recorded_by',
               'recorded_by_name', 'recorded_by_is_milker', 'recorded_via', 'verified_at', 'verified_by_name'}
LEFT_OUT = {'bucket', 'cow_id', 'cow_tag', 'cow_name', 'milkingDate', 'session', 'avg_litres', 'vs_avg_litres',
            'significant_drop', 'anomaly_detected', 'is_saleable', 'milker', 'log_id', 'verified_by', 'amount'}
DAY_FIELDS = {'key', 'day', 'bucket', 'cow_id', 'cow_tag', 'cow_name', 'sessions', 'total_litres', 'avg_litres',
              'vs_avg_litres', 'significant_drop', 'status'}


def _at(day: int, hour: int):
    return datetime(2026, 11, day, hour, 10, tzinfo=timezone.utc)


class DailySlimTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.auth_user.name = 'Wanjiru Kamau'
        milker = Employee(tenant_id=self.tenant.id, full_name='Wanjiru Kamau', user_id=self.auth_user.id,
                          hire_date=date(2026, 1, 1), base_salary=1)
        db.session.add(milker)
        db.session.flush()
        self.cows = [self.create_cow(tag_number=f'T-{i}', name=f'Cow {i}') for i in range(3)]
        for cow in self.cows:
            for day in (22, 23, 24):
                for hour, session in ((3, 'Morning'), (14, 'Evening')):
                    make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=6.5, session_name=session,
                                  timestamp=_at(day, hour), recorded_by=self.auth_user.id,
                                  milker_employee_id=milker.id)
        # A duplicate Morning (saved before duplicates were refused) and a flagged one.
        make_milk_log(tenant=self.tenant, cow_id=self.cows[0].id, amount_liters=2, timestamp=_at(24, 4),
                      recorded_by=self.auth_user.id, anomaly_flag=True)
        db.session.commit()

    def _daily(self, **args):
        response = self.client.get('/api/production/yield/daily', headers=self.headers,
                                   query_string={'date_from': DAY, 'date_to': DAY, **args})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response

    def test_the_slim_fields_are_the_frontends_list(self):
        self.assertEqual(set(SLIM_SESSION_FIELDS), SLIM_FIELDS)

    def test_slim_entry_has_every_listed_field_and_none_of_the_rest(self):
        log_id = self._daily(view='slim').get_json()['items'][1]['sessions']['Morning']['id']
        self.client.patch(f'/api/production/yield/{log_id}/verify', headers=self.headers)
        rows = self._daily(view='slim').get_json()['items']
        for row in rows:
            self.assertEqual(set(row), DAY_FIELDS)
            for entry in filter(None, row['sessions'].values()):
                self.assertEqual(set(entry), SLIM_FIELDS)
                self.assertFalse(set(entry) & LEFT_OUT)
        verified = rows[1]['sessions']['Morning']
        self.assertEqual((verified['status'], verified['verified_by_name']), ('VERIFIED', 'Wanjiru Kamau'))
        self.assertEqual((verified['milker_name'], verified['recorded_by'], verified['recorded_via']),
                         ('Wanjiru Kamau', self.auth_user.id, 'app'))

    def test_slim_and_full_agree_on_every_shared_value(self):
        full, slim = self._daily().get_json(), self._daily(view='slim').get_json()
        self.assertEqual((slim['meta'], slim['summary']), (full['meta'], full['summary']))
        for full_row, slim_row in zip(full['items'], slim['items'], strict=True):
            self.assertEqual({k: full_row[k] for k in DAY_FIELDS - {'sessions'}},
                             {k: slim_row[k] for k in DAY_FIELDS - {'sessions'}})
            for name, entry in slim_row['sessions'].items():
                full_entry = full_row['sessions'][name]
                self.assertEqual(entry, {k: full_entry[k] for k in SLIM_FIELDS} if full_entry else None)
        duplicated = slim['items'][0]
        self.assertEqual((duplicated['sessions']['Morning']['record_count'], duplicated['status']), (2, 'FLAGGED'))

    def test_the_default_is_the_full_entry(self):
        for row in (self._daily().get_json()['items'], self._daily(view='full').get_json()['items']):
            morning = row[0]['sessions']['Morning']
            self.assertTrue(LEFT_OUT - {'amount'} <= set(morning))
            self.assertIn('milker_names', row[0])

    def test_slim_pages_are_much_smaller(self):
        full, slim = len(self._daily().data), len(self._daily(view='slim').data)
        # Measured on 100 cow-days with two sessions each: 159 KB full, 90 KB slim (-44%).
        self.assertLess(slim, full * 0.65, (full, slim))

    def test_an_unknown_view_is_refused(self):
        response = self.client.get('/api/production/yield/daily', headers=self.headers, query_string={'view': 'tiny'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['fields'], {'view': 'invalid'})
