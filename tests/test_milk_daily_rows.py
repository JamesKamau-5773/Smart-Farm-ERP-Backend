"""BR-034: GET /api/production/yield/daily (one row per cow per farm day) and the farm's milking
sessions (GET/PATCH /api/farm/settings, `milking_sessions` in the session payload)."""
from datetime import date, datetime, timezone

from app import db
from app.models.hr import Employee
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_milk_log, make_tenant

DAY = '2026-11-24'


def _at(day: int, hour: int):
    """A UTC time on a November day; 03:00 UTC is 06:00 on the farm (Nairobi)."""
    return datetime(2026, 11, day, hour, 10, tzinfo=timezone.utc)


class DailyRowsTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.owner = self.auth_user
        self.a = self.create_cow(tag_number='A-1', name='Upendo')
        self.b = self.create_cow(tag_number='B-2', name='Neema')
        self.colleague = self.create_user(username='colleague', password='password', role=Role.FARM_HAND, name='Juma Otieno')
        self.me_as_staff = self._employee('Wanjiru Kamau', self.owner.id)
        self.other_staff = self._employee('Juma Otieno', self.colleague.id)
        log = make_milk_log
        # Cow A on the day: Morning milked by the recorder herself, Evening by a colleague.
        self.a_morning = log(tenant=self.tenant, cow_id=self.a.id, amount_liters=6, timestamp=_at(24, 3),
                             recorded_by=self.owner.id, milker_employee_id=self.me_as_staff.id)
        self.a_evening = log(tenant=self.tenant, cow_id=self.a.id, amount_liters=6, session_name='Evening',
                             timestamp=_at(24, 14), recorded_by=self.owner.id, milker_employee_id=self.other_staff.id)
        # Cow A's two previous days: 10 L and 14 L, an average of 12 L a day.
        log(tenant=self.tenant, cow_id=self.a.id, amount_liters=10, timestamp=_at(23, 3), recorded_by=self.owner.id)
        log(tenant=self.tenant, cow_id=self.a.id, amount_liters=7, timestamp=_at(22, 3), recorded_by=self.owner.id)
        log(tenant=self.tenant, cow_id=self.a.id, amount_liters=7, session_name='Evening', timestamp=_at(22, 14),
            recorded_by=self.owner.id)
        # Cow B: one Morning milking the drop rule flagged, no milker on record.
        log(tenant=self.tenant, cow_id=self.b.id, amount_liters=4, timestamp=_at(24, 3), recorded_by=self.owner.id,
            anomaly_flag=True)
        db.session.commit()

    def _employee(self, name, user_id):
        employee = Employee(tenant_id=self.tenant.id, full_name=name, user_id=user_id, hire_date=date(2026, 1, 1),
                            base_salary=1)
        db.session.add(employee)
        db.session.flush()
        return employee

    def _daily(self, **args):
        response = self.client.get('/api/production/yield/daily', headers=self.headers,
                                   query_string={'date_from': DAY, 'date_to': DAY, **args})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def test_one_row_per_cow_per_day_with_its_sessions(self):
        body = self._daily()
        self.assertEqual([row['key'] for row in body['items']], [f'{DAY}|{self.a.id}', f'{DAY}|{self.b.id}'])
        a, b = body['items']
        # Object keys carry no order in JSON: columns are ordered by milking_sessions.
        self.assertEqual(set(a['sessions']), {'Morning', 'Evening'})
        self.assertEqual((a['cow_tag'], a['cow_name'], a['day'], a['bucket']['month']), ('A-1', 'Upendo', DAY, '2026-11'))
        morning = a['sessions']['Morning']
        self.assertEqual((morning['id'], morning['litres'], morning['status']), (self.a_morning.id, '6.0', 'RECORDED'))
        self.assertEqual((morning['milker_name'], morning['recorded_by_name']), ('Wanjiru Kamau', self.owner.name))
        self.assertNotIn('amount', morning)
        self.assertEqual((a['total_litres'], a['avg_litres'], a['vs_avg_litres']), ('12.0', '12.0', '0.0'))
        self.assertEqual((a['status'], a['significant_drop']), ('RECORDED', False))
        self.assertEqual(a['milker_names'], ['Wanjiru Kamau', 'Juma Otieno'])
        self.assertIsNone(b['sessions']['Evening'])
        self.assertEqual((b['total_litres'], b['avg_litres'], b['vs_avg_litres']), ('4.0', None, None))
        self.assertEqual((b['status'], b['significant_drop']), ('FLAGGED', True))
        self.assertEqual(body['meta']['total'], 2)
        self.assertIn('farm_today', body['meta'])
        self.assertEqual(body['summary']['session_counts'], {'Morning': 2, 'Midday': 0, 'Evening': 1})
        self.assertEqual(body['summary']['total_records'], 3)

    def test_an_older_duplicate_is_counted_in_its_session(self):
        self.assertEqual(self._daily()['items'][0]['sessions']['Morning']['record_count'], 1)
        # Saved directly: the API refuses a second record for the same cow, day and session.
        later = make_milk_log(tenant=self.tenant, cow_id=self.a.id, amount_liters=2, timestamp=_at(24, 4),
                              recorded_by=self.owner.id)
        db.session.commit()
        a = self._daily()['items'][0]
        self.assertEqual((a['sessions']['Morning']['id'], a['sessions']['Morning']['record_count']), (later.id, 2))
        self.assertEqual((a['sessions']['Evening']['record_count'], a['total_litres']), (1, '14.0'))

    def test_recorded_by_is_milker_is_true_only_when_known(self):
        a, b = self._daily()['items']
        self.assertIs(a['sessions']['Morning']['recorded_by_is_milker'], True)
        self.assertIs(a['sessions']['Evening']['recorded_by_is_milker'], False)
        self.assertIsNone(b['sessions']['Morning']['recorded_by_is_milker'])  # no milker on record
        self.assertIsNone(b['sessions']['Morning']['milker_name'])  # not recorded: never the recorder
        self.assertEqual(b['milker_names'], [])
        rows = self.client.get('/api/production/yield', headers=self.headers).get_json()['items']
        self.assertEqual({r['id']: r['recorded_by_is_milker'] for r in rows}[self.a_morning.id], True)

    def test_filters_pick_cow_days_and_each_row_shows_the_whole_day(self):
        flagged = self._daily(status='FLAGGED')
        self.assertEqual([row['cow_id'] for row in flagged['items']], [self.b.id])
        evening = self._daily(session='Evening')
        self.assertEqual([row['cow_id'] for row in evening['items']], [self.a.id])
        self.assertEqual(evening['items'][0]['total_litres'], '12.0')
        paged = self._daily(per_page=1, page=2)
        self.assertEqual(([row['cow_id'] for row in paged['items']], paged['meta']['pages']), ([self.b.id], 2))
        everything = self.client.get('/api/production/yield/daily', headers=self.headers).get_json()
        self.assertEqual([row['day'] for row in everything['items']], [DAY, DAY, '2026-11-23', '2026-11-22'])

    def test_columns_follow_the_farm_setting_and_keep_sessions_that_have_records(self):
        make_milk_log(tenant=self.tenant, cow_id=self.b.id, amount_liters=2, session_name='Midday', timestamp=_at(24, 9),
                      recorded_by=self.owner.id)
        db.session.commit()
        b = self._daily()['items'][1]
        self.assertEqual(set(b['sessions']), {'Morning', 'Midday', 'Evening'})
        saved = self.client.patch('/api/farm/settings', headers=self.headers, json={'milking_sessions': ['evening', 'Morning']})
        self.assertEqual(saved.get_json()['milking_sessions'], ['Morning', 'Evening'])
        a = self._daily()['items'][0]
        self.assertEqual(set(a['sessions']), {'Morning', 'Evening'})
        three = self.client.patch('/api/farm/settings', headers=self.headers, json={'milking_sessions': ['Morning', 'Midday', 'Evening']})
        self.assertEqual(three.status_code, 200)
        self.assertEqual(set(self._daily()['items'][0]['sessions']), {'Morning', 'Midday', 'Evening'})


class FarmSettingsTestCase(BaseTestCase):

    def test_defaults_updates_and_session_payload(self):
        headers = self.get_auth_headers(Role.FARMER)
        self.assertEqual(self.client.get('/api/farm/settings', headers=headers).get_json(),
                         {'farm_id': f'farm_{self.farm.id}', 'milking_sessions': ['Morning', 'Evening'],
                          'receipt_phone': None, 'days_to_dry_before_calving': 60, 'warnings': []})
        self.assertEqual(self.client.get('/api/auth/me', headers=headers).get_json()['milking_sessions'], ['Morning', 'Evening'])
        self.client.patch('/api/farm/settings', headers=headers, json={'milking_sessions': ['Morning']})
        self.assertEqual(self.client.get('/api/auth/me', headers=headers).get_json()['milking_sessions'], ['Morning'])
        login = self.client.post('/api/auth/login', json={'username': self.auth_user.username, 'password': 'password'})
        self.assertEqual(login.get_json()['milking_sessions'], ['Morning'])

    def test_bad_sessions_are_refused_with_field_reasons(self):
        headers = self.get_auth_headers(Role.FARMER)
        for value, reason in (([], 'required'), (['Night'], 'invalid'), (['Morning', 'morning'], 'invalid'), ('Morning', 'invalid')):
            response = self.client.patch('/api/farm/settings', headers=headers, json={'milking_sessions': value})
            body = response.get_json()
            self.assertEqual((response.status_code, body['code'], body['fields']),
                             (400, 'VALIDATION_ERROR', {'milking_sessions': reason}), value)

    def test_only_farm_administrators_change_settings(self):
        headers = self.get_auth_headers(Role.FARM_MANAGER)
        self.assertEqual(self.client.get('/api/farm/settings', headers=headers).status_code, 200)
        refused = self.client.patch('/api/farm/settings', headers=headers, json={'milking_sessions': ['Morning']})
        self.assertEqual((refused.status_code, refused.get_json()['code']), (403, 'FORBIDDEN'))
        self.assertNotIn('farm.settings.update', self.client.get('/api/auth/me', headers=headers).get_json()['capabilities'])

    def test_a_cooperative_member_farmer_may_not_change_them(self):
        coop = make_tenant(name='Coop', tenant_type='cooperative')
        db.session.commit()
        member = self.create_user(username='coop_member', password='password', role=Role.FARMER, tenant=coop)
        login = self.client.post('/api/auth/login', json={'username': member.username, 'password': 'password'})
        headers = {'Authorization': f"Bearer {login.get_json()['access_token']}"}
        refused = self.client.patch('/api/farm/settings', headers=headers, json={'milking_sessions': ['Morning']})
        self.assertEqual(refused.status_code, 403)
