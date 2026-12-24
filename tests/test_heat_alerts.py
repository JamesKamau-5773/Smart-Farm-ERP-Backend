"""Predicted heat windows: the rule, GET /api/v1/breeding/heats-due and the daily heat alerts."""
from datetime import datetime, time, timedelta, timezone
from unittest import mock

from app import db
from app.models.livestock import BreedingLog, HeatObservation
from app.models.notification import Notification, NotificationKind
from app.models.user import Role
from app.services.heat_alert_service import HeatAlertService, predict_window
from app.services.notification_audience import visible_kinds
from app.services.page_access import stored_page_access
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_cow, make_tenant

TODAY_KIND, TOMORROW_KIND = NotificationKind.HEAT_WINDOW_OPENS_TODAY, NotificationKind.HEAT_WINDOW_OPENS_TOMORROW


class PredictWindowTests(BaseTestCase):
    def test_the_rule(self):
        today = farm_today()
        ago = lambda days: today - timedelta(days=days)  # noqa: E731
        later = lambda days: today + timedelta(days=days)  # noqa: E731
        cases = [
            ('heat 10 days ago', (ago(10), None, None), (later(8), later(14), 'heat_observation')),
            # The next predicted heat is day 21, so the following window is day 39 to day 45.
            ('heat 40 days ago: next cycle', (ago(40), None, None), (ago(1), later(5), 'heat_observation')),
            ('pending AI 20 days ago: open', (None, ago(20), 'Pending'), (ago(2), later(4), 'insemination')),
            ('pending AI 30 days ago: none', (None, ago(30), 'Pending'), None),
            ('failed AI 40 days ago: next cycle', (None, ago(40), 'Failed'), (ago(1), later(5), 'insemination')),
            ('pregnant', (ago(50), ago(40), 'Pregnant'), None),
            ('calved since the heat', (ago(300), ago(290), 'Calved'), None),
            ('heat after a pregnant AI', (ago(10), ago(300), 'Pregnant'), (later(8), later(14), 'heat_observation')),
            ('nothing recorded', (None, None, None), None),
        ]
        for label, (heat, ai, status), expected in cases:
            with self.subTest(label):
                self.assertEqual(predict_window(heat, ai, status, today), expected)


class HeatsDueTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(role=Role.FARMER)
        self.today = farm_today()

    def _heat(self, days_ago, tenant=None, **cow_fields):
        tenant = tenant or self.tenant
        cow = make_cow(tenant=tenant, tag_number=cow_fields.pop('tag'), **cow_fields)
        seen = self.today - timedelta(days=days_ago)
        db.session.add(HeatObservation(
            tenant_id=tenant.id, cow_id=cow.id, observed_at=datetime.combine(seen, time(9), tzinfo=timezone.utc),
            next_window_start=seen + timedelta(days=18), next_window_end=seen + timedelta(days=24),
        ))
        return cow

    def _ai(self, days_ago, status, tag):
        cow = make_cow(tenant=self.tenant, tag_number=tag)
        db.session.add(BreedingLog(tenant_id=self.tenant.id, cow_id=cow.id, status=status,
                                   insemination_date=self.today - timedelta(days=days_ago)))
        return cow


class HeatsDueTests(HeatsDueTestCase):
    def test_window_and_exclusions(self):
        soon = self._heat(13, tag='SOON', name='Soon')             # opens in 5 days
        returning = self._ai(20, 'Pending', tag='RETURN')         # return-to-heat window open now
        self._heat(2, tag='LATER')                                 # opens in 16 days
        self._heat(13, tag='PREG', pregnancy_status='Pregnant')
        self._heat(13, tag='GONE', is_active=False)
        self._heat(13, tag='SOLD', status='Sold')
        self._heat(13, tag='DIED', status='Died')
        self._ai(20, 'Pregnant', tag='CONFIRMED')
        self._heat(13, tenant=make_tenant(name='Other farm'), tag='FOREIGN')
        db.session.commit()

        body = self.client.get('/api/v1/breeding/heats-due', headers=self.headers).get_json()
        self.assertEqual((body['days'], body['as_of'], body['count']), (7, self.today.isoformat(), 2))
        self.assertEqual(body['items'][0], {
            'cow_id': returning.id, 'name': 'RETURN', 'tag_number': 'RETURN',
            'window_start': (self.today - timedelta(days=2)).isoformat(),
            'window_end': (self.today + timedelta(days=4)).isoformat(),
            'days_until_start': -2, 'is_open': True, 'basis': 'insemination',
        })
        self.assertEqual((body['items'][1]['cow_id'], body['items'][1]['days_until_start'], body['items'][1]['is_open']),
                         (soon.id, 5, False))

        three = self.client.get('/api/v1/breeding/heats-due?days=3', headers=self.headers).get_json()
        self.assertEqual([item['tag_number'] for item in three['items']], ['RETURN'])
        thirty = self.client.get('/api/v1/breeding/heats-due?days=30', headers=self.headers).get_json()
        self.assertEqual([item['tag_number'] for item in thirty['items']], ['RETURN', 'SOON', 'LATER'])

    def test_days_must_be_1_to_30(self):
        for days in ('0', '31', 'week'):
            with self.subTest(days=days):
                response = self.client.get(f'/api/v1/breeding/heats-due?days={days}', headers=self.headers)
                self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'days': 'invalid'}))


class HeatsDueAccessTests(HeatsDueTestCase):
    """breeding.heats_due.view: farm hands see heats due without the breeding page; every other
    breeding route stays behind that page, and the bell shows them only drying reminders."""

    def test_farm_hand_sees_heats_due_and_nothing_else_of_breeding(self):
        self._heat(13, tag='SOON')
        db.session.commit()
        hand = self.get_auth_headers(role=Role.FARM_HAND)
        self.assertNotIn('breeding', stored_page_access(self.auth_user))
        response = self.client.get('/api/v1/breeding/heats-due', headers=hand)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual([item['tag_number'] for item in response.get_json()['items']], ['SOON'])
        capabilities = self.client.get('/api/auth/me', headers=hand).get_json()['capabilities']
        self.assertIn('breeding.heats_due.view', capabilities)
        self.assertIn('notifications.view', capabilities)
        self.assertEqual(visible_kinds(self.auth_user), ['DRYING_REMINDER'])
        for method, path, kwargs in [('get', '/api/breeding', {}), ('post', '/api/breeding', {'json': {}}),
                                     ('get', '/api/v1/breeding/heat-observations', {}),
                                     ('patch', '/api/v1/breeding/insemination/1/outcome', {'json': {}})]:
            with self.subTest(f'{method.upper()} {path}'):
                self.assertEqual(getattr(self.client, method)(path, headers=hand, **kwargs).status_code, 403)

    def test_a_role_without_it_is_refused_unless_granted_the_breeding_page(self):
        customer = self.get_auth_headers(role=Role.CUSTOMER)
        self.assertEqual(self.client.get('/api/v1/breeding/heats-due', headers=customer).status_code, 403)
        self.auth_user.page_access = ['breeding']
        db.session.commit()
        self.assertEqual(self.client.get('/api/v1/breeding/heats-due', headers=customer).status_code, 200)


class HeatObservationByFarmHandTests(HeatsDueTestCase):
    """breeding.heat_observation.create: a farm hand records a heat for a cow still in the herd on
    their own farm, observed today or earlier (the farm's calendar, Africa/Nairobi)."""

    def _observe(self, headers, cow_id, observed_at=None):
        # 09:00 UTC is 12:00 in Nairobi: the same farm day.
        observed_at = observed_at or datetime.combine(self.today, time(9), tzinfo=timezone.utc).isoformat()
        return self.client.post('/api/v1/breeding/heat-observations', headers=headers,
                                json={'cow_id': cow_id, 'observed_at': observed_at, 'intensity': 'HIGH'})

    def test_farm_hand_records_a_heat_and_heats_due_rolls_forward(self):
        cow = self._heat(40, tag='CYCLE')                      # window open now (day 39 to 45)
        db.session.commit()
        hand = self.get_auth_headers(role=Role.FARM_HAND)
        self.assertIn('breeding.heat_observation.create',
                      self.client.get('/api/auth/me', headers=hand).get_json()['capabilities'])
        response = self._observe(hand, cow.id)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.get_json()['created_by'], self.auth_user.id)
        self.assertEqual(HeatObservation.query.filter_by(cow_id=cow.id).count(), 2)
        due = self.client.get('/api/v1/breeding/heats-due?days=30', headers=hand).get_json()
        self.assertEqual([(i['tag_number'], i['window_start'], i['window_end'], i['basis']) for i in due['items']], [
            ('CYCLE', (self.today + timedelta(days=18)).isoformat(), (self.today + timedelta(days=24)).isoformat(),
             'heat_observation')])

    def test_farm_hand_only_for_a_cow_in_the_herd_on_their_farm(self):
        foreign = make_cow(tenant=make_tenant(name='Other farm'), tag_number='FOREIGN')
        sold = make_cow(tenant=self.tenant, tag_number='SOLD', status='Sold')
        died = make_cow(tenant=self.tenant, tag_number='DIED', status='Died')
        archived = make_cow(tenant=self.tenant, tag_number='GONE', is_active=False)
        db.session.commit()
        hand = self.get_auth_headers(role=Role.FARM_HAND)
        self.assertEqual(self._observe(hand, foreign.id).status_code, 404)
        for cow in (sold, died, archived):
            with self.subTest(cow.tag_number):
                response = self._observe(hand, cow.id)
                self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'cow_id': 'not_in_herd'}))
        self.assertEqual(HeatObservation.query.count(), 0)

    def test_the_herd_rule_holds_for_every_role(self):
        sold = make_cow(tenant=self.tenant, tag_number='SOLD', status='Sold')
        db.session.commit()
        response = self._observe(self.get_auth_headers(role=Role.VET), sold.id)
        self.assertEqual((response.status_code, response.get_json()['code'], response.get_json()['fields']),
                         (400, 'VALIDATION_ERROR', {'cow_id': 'not_in_herd'}))

    def test_observed_at_cannot_be_on_a_later_farm_day(self):
        cow = make_cow(tenant=self.tenant, tag_number='FUTURE')
        db.session.commit()
        headers = self.headers                                 # the farmer signed in by setUp
        tomorrow = datetime.combine(self.today + timedelta(days=1), time(9), tzinfo=timezone.utc).isoformat()
        # 22:30 UTC today is 01:30 tomorrow in Nairobi: already a later farm day.
        tonight_utc = datetime.combine(self.today, time(22, 30), tzinfo=timezone.utc).isoformat()
        for observed_at in (tomorrow, tonight_utc):
            with self.subTest(observed_at):
                response = self._observe(headers, cow.id, observed_at)
                self.assertEqual((response.status_code, response.get_json()['code'], response.get_json()['fields']),
                                 (400, 'VALIDATION_ERROR', {'observed_at': 'in_future'}))
        self.assertEqual(HeatObservation.query.count(), 0)

    def test_a_back_dated_heat_is_recorded(self):
        cow = make_cow(tenant=self.tenant, tag_number='BACK')
        db.session.commit()
        seen = self.today - timedelta(days=5)
        response = self._observe(self.get_auth_headers(role=Role.FARM_HAND), cow.id,
                                 datetime.combine(seen, time(9), tzinfo=timezone.utc).isoformat())
        self.assertEqual(response.status_code, 201, response.get_json())
        body = response.get_json()
        self.assertEqual((body['next_window_start'], body['next_window_end']),
                         ((seen + timedelta(days=18)).isoformat(), (seen + timedelta(days=24)).isoformat()))


class DailyHeatAlertTests(HeatsDueTestCase):
    def test_today_and_tomorrow_once_each(self):
        opens_today = self._heat(18, tag='TODAY', name='Wanjiru')
        opens_tomorrow = self._heat(17, tag='TOMORROW')
        self._heat(16, tag='IN-TWO-DAYS')
        self._heat(18, tag='PREG', pregnancy_status='Pregnant')
        demo = make_tenant(name='Demo')
        demo.is_demo = True
        self._heat(18, tenant=demo, tag='DEMO')
        db.session.commit()

        from app.tasks import breeding_tasks, notification_tasks
        with mock.patch.object(notification_tasks.send_email_task, 'delay'):
            self.assertEqual(breeding_tasks.send_heat_window_notifications(), {'farms': 1, 'created': 2})
            self.assertEqual(breeding_tasks.send_heat_window_notifications(), {'farms': 1, 'created': 0})

        rows = {n.kind: n for n in Notification.query.all()}
        self.assertEqual(set(rows), {TODAY_KIND, TOMORROW_KIND})
        self.assertEqual((rows[TODAY_KIND].subject_id, rows[TODAY_KIND].cow_id, rows[TODAY_KIND].due_date),
                         (opens_today.id, opens_today.id, self.today))
        self.assertIn("Wanjiru's heat window opens today", rows[TODAY_KIND].message_en)
        self.assertIn('kinaanza leo', rows[TODAY_KIND].message_sw)
        self.assertEqual((rows[TOMORROW_KIND].subject_id, rows[TOMORROW_KIND].due_date),
                         (opens_tomorrow.id, self.today + timedelta(days=1)))

    def test_the_next_cycle_is_a_new_alert(self):
        cow = self._heat(18, tag='CYCLE')
        db.session.commit()
        from app.tasks import notification_tasks
        with mock.patch.object(notification_tasks.send_email_task, 'delay'):
            self.assertEqual(HeatAlertService.notify(self.tenant.id, self.today)[TODAY_KIND], 1)
            next_cycle = self.today + timedelta(days=21)
            self.assertEqual(HeatAlertService.notify(self.tenant.id, next_cycle)[TODAY_KIND], 1)
        self.assertEqual(sorted(n.due_date for n in Notification.query.filter_by(subject_id=cow.id)),
                         [self.today, self.today + timedelta(days=21)])
