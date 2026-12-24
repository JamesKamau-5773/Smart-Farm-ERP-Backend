"""When to dry a cow, confirming it, and the question whether she dried by herself."""
from datetime import timedelta

import time_machine

from app import db
from app.models.drying import StillMilkingAnswer
from app.models.livestock import AnimalTimelineEvent, BreedingLog, Cow
from app.models.supply import MilkDropAlert
from app.models.user import Role
from app.utils.clock import utc_now
from tests.drying_base import DryingTestCase
from tests.factories import make_cow, make_farm, make_tenant

NOTHING = {'due_date': None, 'source': None, 'state': 'none', 'days_left': None, 'expected_calving_date': None}


class FarmSettingTests(DryingTestCase):
    FIELD = 'days_to_dry_before_calving'

    def test_the_default_is_60_days(self):
        self.assertEqual(self.client.get('/api/farm/settings', headers=self.headers).get_json()[self.FIELD], 60)

    def test_whole_numbers_from_30_to_90_are_accepted(self):
        for days in (30, 45, 90):
            with self.subTest(days):
                response = self.settings(**{self.FIELD: days})
                self.assertEqual((response.status_code, response.get_json()[self.FIELD], response.get_json()['warnings']),
                                 (200, days, []) if days >= 45 else (200, days, response.get_json()['warnings']))

    def test_anything_else_is_refused_and_nothing_changes(self):
        for days in (29, 91, 45.5, '60', None, True, [60]):
            with self.subTest(days=days):
                response = self.settings(**{self.FIELD: days})
                self.assertEqual((response.status_code, response.get_json()['fields']), (400, {self.FIELD: 'invalid'}))
        self.assertEqual(self.client.get('/api/farm/settings', headers=self.headers).get_json()[self.FIELD], 60)

    def test_below_45_is_saved_with_a_warning(self):
        body = self.settings(**{self.FIELD: 44}).get_json()
        self.assertEqual(body[self.FIELD], 44)
        self.assertEqual([(w['code'], w['field']) for w in body['warnings']], [('SHORT_DRY_PERIOD', self.FIELD)])

    def test_every_read_has_the_warning_while_the_setting_is_short(self):
        def warnings():
            return [w['code'] for w in self.client.get('/api/farm/settings', headers=self.headers).get_json()['warnings']]
        self.assertEqual(warnings(), [])
        self.settings(**{self.FIELD: 44})
        self.assertEqual(warnings(), ['SHORT_DRY_PERIOD'])
        saved = self.settings(milking_sessions=['Morning']).get_json()      # another setting
        self.assertEqual([w['code'] for w in saved['warnings']], ['SHORT_DRY_PERIOD'])
        self.settings(**{self.FIELD: 45})
        self.assertEqual(warnings(), [])

    def test_a_farm_hand_may_not_change_it(self):
        hand = self.get_auth_headers(role=Role.FARM_HAND)
        self.assertEqual(self.client.patch('/api/farm/settings', headers=hand, json={self.FIELD: 50}).status_code, 403)


class DueDateTests(DryingTestCase):
    def test_states_around_the_due_date(self):
        for calves_in, state in ((75, 'none'), (74, 'upcoming'), (61, 'upcoming'), (60, 'due'), (59, 'overdue')):
            with self.subTest(calves_in=calves_in):
                cow = self.pregnant(f'C{calves_in}', calves_in)
                db.session.commit()
                self.assertEqual(self.drying(cow), {
                    'due_date': self.day(calves_in - 60).isoformat(), 'source': 'farm', 'state': state,
                    'days_left': calves_in - 60, 'expected_calving_date': self.day(calves_in).isoformat()})

    def test_without_a_calving_date(self):
        cow = self.pregnant('UNDATED', None)
        db.session.commit()
        self.assertEqual(self.drying(cow), {**NOTHING, 'state': 'no_calving_date'})

    def test_the_confirmed_insemination_gives_a_calving_date_missing_on_the_cow(self):
        cow = self.pregnant('OLDER', None)
        db.session.add(BreedingLog(tenant_id=self.tenant.id, cow_id=cow.id, insemination_date=self.day(-220),
                                   status='Pregnant', expected_calving_date=self.day(60)))
        db.session.commit()
        self.assertEqual((self.drying(cow)['state'], self.drying(cow)['expected_calving_date']),
                         ('due', self.day(60).isoformat()))

    def test_only_cows_in_milk_and_pregnant(self):
        heifer = make_cow(tenant=self.tenant, tag_number='HEIFER', status='Heifer', date_of_birth=self.day(-700),
                          pregnancy_status='Pregnant', due_date=self.day(10))
        dry = self.pregnant('DRY', 10, status='Dry')
        served = self.milking('SERVED', due_date=self.day(10))
        db.session.add(BreedingLog(tenant_id=self.tenant.id, cow_id=served.id, insemination_date=self.day(-230),
                                   status='Pending', expected_calving_date=self.day(50)))
        archived = self.pregnant('GONE', 10, is_active=False)
        db.session.commit()
        for cow in (heifer, dry, served, archived):
            with self.subTest(cow.tag_number):
                self.assertEqual(self.drying(cow), NOTHING)
        self.assertEqual(self.board()['items'], [])

    def test_changing_the_setting_moves_milking_cows_and_not_dried_ones(self):
        milking, dried = self.pregnant('MILKING', 70), self.pregnant('DRIED', 70)
        db.session.commit()
        self.assertEqual(self.dry_off(dried, dry_date=self.day(-3).isoformat()).status_code, 200)
        self.settings(days_to_dry_before_calving=80)
        self.assertEqual((self.drying(milking)['due_date'], self.drying(milking)['state']),
                         (self.day(-10).isoformat(), 'overdue'))
        body = self.client.get(f'/api/animals/{dried.id}', headers=self.headers).get_json()
        self.assertEqual((body['dry_date'], body['drying']), (self.day(-3).isoformat(), NOTHING))

    def test_every_animal_answer_has_it(self):
        cow = self.pregnant('C1', 60)
        db.session.commit()
        herd = self.client.get('/api/herd', headers=self.headers).get_json()
        answers = {'herd': herd['items'][0],
                   'cows': self.client.get('/api/herd/cows', headers=self.headers).get_json()[0],
                   'patch': self.patch(cow, name='Malkia').get_json()}
        for name, answer in answers.items():
            with self.subTest(name):
                self.assertEqual(answer['drying']['state'], 'due')

    def test_an_overdue_cow_stays_lactating_and_on_the_milking_list(self):
        cow = self.pregnant('LATE', 5)
        db.session.commit()
        self.assertEqual(self.drying(cow)['state'], 'overdue')
        listed = self.client.get('/api/herd?milking_status=Lactating', headers=self.headers).get_json()
        self.assertEqual([(i['tag_number'], i['milking_status']) for i in listed['items']], [('LATE', 'Lactating')])
        self.assertEqual(db.session.get(Cow, cow.id).status, 'Lactating')

    def test_the_day_is_nairobis(self):
        cow = self.pregnant('C1', 60)
        db.session.commit()
        with time_machine.travel(f'{self.day(0).isoformat()}T21:30:00+00:00', tick=False):  # 00:30 the next day
            headers = self.client.post('/api/auth/login', json={'username': self.owner.username, 'password': 'password'})
            bearer = {'Authorization': f"Bearer {headers.get_json()['access_token']}"}
            body = self.client.get(f'/api/animals/{cow.id}', headers=bearer).get_json()
        self.assertEqual((body['drying']['state'], body['drying']['days_left']), ('overdue', -1))


class PlannedDateTests(DryingTestCase):
    def planned(self, calves_in=100, plan=20):
        cow = self.pregnant('C1', calves_in)
        db.session.commit()
        response = self.patch(cow, planned_dry_date=self.day(plan).isoformat())
        self.assertEqual(response.status_code, 200, response.get_json())
        return cow

    def test_it_wins_over_the_setting_and_can_be_cleared(self):
        cow = self.planned()
        self.assertEqual((self.drying(cow)['due_date'], self.drying(cow)['source']), (self.day(20).isoformat(), 'cow'))
        self.settings(days_to_dry_before_calving=90)
        self.assertEqual(self.drying(cow)['due_date'], self.day(20).isoformat())
        self.patch(cow, planned_dry_date=None)
        self.assertEqual((self.drying(cow)['due_date'], self.drying(cow)['source']), (self.day(10).isoformat(), 'farm'))

    def test_other_edits_keep_it(self):
        cow = self.planned()
        self.patch(cow, name='Malkia')
        self.assertEqual(self.drying(cow)['source'], 'cow')

    def test_refusals(self):
        cow, open_cow = self.planned(), self.milking('OPEN')
        db.session.commit()
        for target, body, reason in (
            (cow, {'planned_dry_date': self.day(100).isoformat()}, 'not_before_calving'),
            (cow, {'planned_dry_date': self.day(-251).isoformat()}, 'before_last_calving'),
            (cow, {'planned_dry_date': '10/12/2026'}, 'invalid'),
            (cow, {'due_date': self.day(15).isoformat()}, 'not_before_calving'),
            (open_cow, {'planned_dry_date': self.day(5).isoformat()}, 'not_milking_and_pregnant'),
        ):
            with self.subTest(reason):
                response = self.patch(target, **body)
                self.assertEqual((response.status_code, response.get_json().get('fields')),
                                 (400, {'planned_dry_date': reason}))
        self.assertEqual(self.drying(cow)['due_date'], self.day(20).isoformat())

    def test_it_is_cleared_when_the_pregnancy_or_the_milking_ends(self):
        def served_again(cow):
            return self.client.post('/api/breeding', headers=self.headers, json={
                'cow_id': cow.id, 'provided_by': 'VET', 'external_sire_code': 'S1',
                'insemination_date': self.today.isoformat()})

        ends = {
            'lost': lambda cow: self.patch(cow, breeding_status='Open'),
            'served again': served_again,
            'dried': self.dry_off,
            'dried in the form': lambda cow: self.patch(cow, milking_status='Dry'),
            'calved': lambda cow: self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                                                   json={'delivery_outcome': 'Live Birth'}),
            'sold': lambda cow: self.patch(cow, current_status='Sold'),
            'made inactive': lambda cow: self.patch(cow, is_active=False),
            'archived': lambda cow: self.client.delete(f'/api/animals/{cow.id}', headers=self.headers),
        }
        for number, (label, end) in enumerate(ends.items()):
            with self.subTest(label):
                cow = self.pregnant(f'E{number}', 100, planned_dry_date=self.day(20))
                db.session.commit()
                response = end(cow)
                self.assertIn(response.status_code, (200, 201), response.get_json())
                db.session.expire_all()
                self.assertIsNone(db.session.get(Cow, cow.id).planned_dry_date)
                self.assertEqual(self.drying(cow), NOTHING)

    def test_undoing_a_calving_brings_it_back(self):
        cow = self.planned()
        calving = self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                                   json={'delivery_outcome': 'Live Birth'}).get_json()
        undone = self.client.post(f"/api/animals/{cow.id}/calvings/{calving['event']['id']}/undo",
                                  headers=self.headers, json={'reason': 'Wrong cow'})
        self.assertEqual(undone.status_code, 200, undone.get_json())
        self.assertEqual((self.drying(cow)['due_date'], self.drying(cow)['source']), (self.day(20).isoformat(), 'cow'))


class DryOffTests(DryingTestCase):
    def setUp(self):
        super().setUp()
        self.cow = self.pregnant('C1', 50)
        db.session.commit()

    def test_confirming_dries_her_and_writes_one_event(self):
        response = self.dry_off(self.cow, dry_date=self.day(-2).isoformat(), reason='natural', notes=' Stopped ')
        self.assertEqual(response.status_code, 200, response.get_json())
        animal = response.get_json()['animal']
        self.assertEqual((animal['milking_status'], animal['breeding_status'], animal['dry_date'], animal['drying']),
                         ('Dry', 'Pregnant', self.day(-2).isoformat(), NOTHING))
        items = self.client.get(f'/api/animals/{self.cow.id}/events?category=Breeding', headers=self.headers
                                ).get_json()['items']
        self.assertEqual([(i['event_type'], i['category']) for i in items], [('dry_off', 'Breeding')])
        details = items[0]['drying_details']
        self.assertEqual({key: details[key] for key in ('dry_date', 'reason', 'notes', 'expected_calving_date', 'confirmed_by')},
                         {'dry_date': self.day(-2).isoformat(), 'reason': 'natural', 'notes': 'Stopped',
                          'expected_calving_date': self.day(50).isoformat(),
                          'confirmed_by': {'id': self.owner.id, 'name': 'test_farmer'}})
        self.assertTrue(details['confirmed_at'])
        self.assertEqual(response.get_json()['event'], items[0])

    def test_the_date_is_today_unless_given(self):
        self.assertEqual(self.dry_off(self.cow).get_json()['animal']['dry_date'], self.today.isoformat())

    def test_bad_requests_change_nothing(self):
        for body, fields in (
            ({'dry_date': self.day(1).isoformat()}, {'dry_date': 'in_future'}),
            ({'dry_date': self.day(-251).isoformat()}, {'dry_date': 'before_calving'}),
            ({'dry_date': 'yesterday'}, {'dry_date': 'invalid'}),
            ({'reason': None}, {'reason': 'required'}),
            ({'reason': 'bored'}, {'reason': 'invalid'}),
            ({'notes': 5}, {'notes': 'invalid'}),
        ):
            with self.subTest(fields=fields):
                response = self.dry_off(self.cow, **body)
                self.assertEqual((response.status_code, response.get_json()['fields']), (400, fields))
        self.assertEqual(self.drying(self.cow)['state'], 'overdue')
        self.assertEqual(AnimalTimelineEvent.query.count(), 0)

    def test_refused_while_milk_is_recorded_on_or_after_the_date(self):
        self.milk(self.cow, 5, 6, 3, 1)
        self.milk(self.cow, 5, 1, session='Evening')
        db.session.commit()
        response = self.dry_off(self.cow, dry_date=self.day(-3).isoformat())
        self.assertEqual((response.status_code, response.get_json()['code']), (409, 'MILK_AFTER_DRY_DATE'))
        self.assertEqual(response.get_json()['details'], {
            'cow_id': self.cow.id, 'dry_date': self.day(-3).isoformat(),
            'milk_dates': [self.day(-3).isoformat(), self.day(-1).isoformat()]})
        self.assertEqual(self.drying(self.cow)['state'], 'overdue')
        self.assertEqual(self.dry_off(self.cow).status_code, 200)

    def test_only_a_lactating_cow(self):
        self.assertEqual(self.dry_off(self.cow).status_code, 200)
        again = self.dry_off(self.cow)
        self.assertEqual((again.status_code, again.get_json()['code'], again.get_json()['details']),
                         (409, 'COW_NOT_LACTATING', {'cow_id': self.cow.id, 'milking_status': 'Dry'}))
        self.assertEqual(AnimalTimelineEvent.query.count(), 1)

    def test_another_farms_cow_cannot_be_dried(self):
        other = make_tenant(name='Other farm')
        make_farm(tenant=other)
        foreign = self.pregnant('FOREIGN', 10, tenant=other)
        db.session.commit()
        self.assertEqual(self.dry_off(foreign).status_code, 404)
        self.assertEqual(self.still_milking(foreign).status_code, 404)
        self.assertEqual(db.session.get(Cow, foreign.id).status, 'Lactating')
        self.assertEqual(self.board()['meta']['total'], 1)

    def test_an_archived_cow_cannot_be_dried(self):
        gone = self.milking('GONE', is_active=False)
        db.session.commit()
        self.assertEqual(self.dry_off(gone).status_code, 409)

    def test_the_edit_form_still_dries_her_without_an_event(self):
        self.milk(self.cow, 5, 0)
        db.session.commit()
        body = self.patch(self.cow, milking_status='Dry').get_json()
        self.assertEqual((body['milking_status'], body['dry_date'], body['drying']), ('Dry', self.today.isoformat(), NOTHING))
        self.assertEqual(AnimalTimelineEvent.query.count(), 0)

    def test_a_customer_is_refused(self):
        customer = self.get_auth_headers(role=Role.CUSTOMER)
        self.assertEqual(self.dry_off(self.cow, headers=customer).status_code, 403)


class DriedByHerselfTests(DryingTestCase):
    def test_five_low_days_are_a_question_and_never_a_change(self):
        low, four, edge = self.milking('LOW'), self.milking('FOUR'), self.milking('EDGE')
        self.milk(low, 0.5, 1, 2, 3, 5, 6)
        self.milk(low, 0.5, 1, 2, 3, 5, 6, session='Evening')   # exactly 1 L a day
        self.milk(low, 12, 8)
        self.milk(four, 0.5, 1, 2, 3, 4)
        self.milk(edge, 0.5, 1, 2, 3, 4, 5)
        self.milk(edge, 0.6, 3, session='Evening')              # 1.1 L that day
        db.session.commit()
        body = self.board('?state=suspected_dry')
        self.assertEqual([(i['tag_number'], i['question'], i['milking_status'], i['last_milk_date'])
                          for i in body['items']], [('LOW', 'suspected_dry', 'Lactating', self.day(-1).isoformat())])
        self.assertEqual(body['counts']['suspected_dry'], 1)

    def test_every_animal_answer_has_the_question_of_the_drying_list(self):
        low, missing, other = self.milking('LOW'), self.milking('MISSING'), self.milking('OTHER')
        dry, sold = self.milking('DRY', status='Dry'), self.milking('ARCHIVED', is_active=False)
        for cow in (low, dry, sold):
            self.milk(cow, 0.5, 1, 2, 3, 4, 5)
        self.milk(other, 10, 1, 2, 3, 4, 5)
        db.session.commit()

        def check(expected):
            on_list = {item['tag_number']: item['question'] for item in self.board()['items']}
            self.assertEqual(on_list, {tag: question for tag, question in expected.items() if question})
            herd = self.client.get('/api/herd?include_inactive=true', headers=self.headers).get_json()['items']
            cows = self.client.get('/api/herd/cows', headers=self.headers).get_json()
            for name, answer in (('herd', herd), ('cows', cows)):
                self.assertEqual({a['tag_number']: a['drying_question'] for a in answer}, expected, name)
            for cow in (low, missing, other, dry, sold):
                animal = self.client.get(f'/api/animals/{cow.id}', headers=self.headers).get_json()
                self.assertEqual(animal['drying_question'], expected[cow.tag_number], cow.tag_number)

        nothing = {'OTHER': None, 'DRY': None, 'ARCHIVED': None}
        check({'LOW': 'suspected_dry', 'MISSING': 'missing_records', **nothing})
        self.still_milking(low)
        check({'LOW': None, 'MISSING': 'missing_records', **nothing})

    def test_low_days_before_her_last_calving_do_not_count(self):
        cow = self.milking('FRESH', last_calving_date=self.day(-3))
        self.milk(cow, 0.5, 2, 3, 4, 5, 6)
        db.session.commit()
        self.assertEqual(self.in_state('suspected_dry'), [])

    def test_missing_days_only_when_other_cows_were_recorded(self):
        missing, other = self.milking('MISSING'), self.milking('OTHER')
        db.session.commit()
        self.assertEqual(self.in_state('missing_records'), [])      # the farm recorded nothing at all
        self.milk(other, 10, 1, 2, 3, 4)
        db.session.commit()
        self.assertEqual(self.in_state('missing_records'), [])      # no record for anyone five days ago
        self.milk(other, 10, 5)
        self.milk(missing, 10, 6)
        db.session.commit()
        self.assertEqual(self.in_state('missing_records'), ['MISSING'])
        self.milk(missing, 10, 0)
        db.session.commit()
        self.assertEqual(self.in_state('missing_records'), [])      # recorded today

    def test_a_cow_not_in_milk_on_the_farm_all_those_days_is_not_missing(self):
        other = self.milking('OTHER')
        self.milk(other, 10, 1, 2, 3, 4, 5)
        self.milking('CALVED', last_calving_date=self.day(-2))
        self.milking('NEW', created_at=utc_now() - timedelta(days=1))
        self.milking('DRY', status='Dry')
        db.session.commit()
        self.assertEqual(self.in_state('missing_records'), [])

    def test_still_milking_hides_the_question_for_14_days(self):
        low, missing, other = self.milking('LOW'), self.milking('MISSING'), self.milking('OTHER')
        self.milk(low, 0.5, 1, 2, 3, 4, 5)
        self.milk(other, 10, *range(1, 6))
        db.session.commit()
        for cow, state in ((low, 'suspected_dry'), (missing, 'missing_records')):
            self.assertEqual(self.in_state(state), [cow.tag_number])
            response = self.still_milking(cow)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual((response.get_json()['cow_id'], response.get_json()['hidden_until'],
                              response.get_json()['answered_by']['id']),
                             (cow.id, self.day(14).isoformat(), self.owner.id))
            self.assertEqual(self.in_state(state), [])
        self.assertEqual(self.board()['counts']['suspected_dry'], 0)
        for answered_ago, shown in ((13, []), (14, ['LOW'])):
            answer = StillMilkingAnswer.query.filter_by(cow_id=low.id).one()
            answer.answered_at = utc_now() - timedelta(days=answered_ago)
            db.session.commit()
            self.assertEqual(self.in_state('suspected_dry'), shown)

    def test_a_second_tap_keeps_the_first_answer(self):
        cow = self.milking('LOW')
        db.session.commit()
        first, second = self.still_milking(cow).get_json(), self.still_milking(cow).get_json()
        self.assertEqual(first, second)
        self.assertEqual(StillMilkingAnswer.query.count(), 1)

    def test_still_milking_is_for_cows_in_milk(self):
        dry = self.milking('DRY', status='Dry')
        db.session.commit()
        self.assertEqual(self.still_milking(dry).get_json()['code'], 'COW_NOT_LACTATING')

    def test_no_milk_drop_alert_for_a_cow_already_in_question(self):
        low, dropping = self.milking('LOW'), self.milking('DROP')
        self.milk(low, 1, 1, 2, 3, 4, 5)
        self.milk(dropping, 12, 1, 2, 3, 4, 5)
        db.session.commit()
        for cow in (low, dropping):
            response = self.client.post('/api/production/yield', headers=self.headers, json={
                'cow_id': cow.id, 'amount': 0.5, 'session': 'Morning', 'milking_date': self.today.isoformat()})
            self.assertEqual((response.status_code, response.get_json()['anomaly_detected']), (201, True))
        self.assertEqual([alert.cow_id for alert in MilkDropAlert.query], [dropping.id])


class BoardTests(DryingTestCase):
    def test_states_counts_order_and_pages(self):
        self.pregnant('SOON', 70)
        self.pregnant('TODAY', 60)
        self.pregnant('LATE', 55)
        self.pregnant('LATER', 40)
        self.pregnant('UNDATED', None)
        self.pregnant('FAR', 200)
        low = self.pregnant('LOW', 50)
        self.milk(low, 0.5, 1, 2, 3, 4, 5)
        db.session.commit()
        body = self.board()
        # The cows without any record are missing: LOW was recorded on each of the five days.
        counts = {'upcoming': 1, 'due': 1, 'overdue': 3, 'no_calving_date': 1, 'suspected_dry': 1, 'missing_records': 6,
                  'to_dry': 5}
        self.assertEqual(body['counts'], counts)
        self.assertEqual([i['tag_number'] for i in body['items']],
                         ['LATER', 'LOW', 'LATE', 'TODAY', 'SOON', 'FAR', 'UNDATED'])
        self.assertEqual(self.in_state('overdue'), ['LATER', 'LOW', 'LATE'])
        page = self.board('?state=overdue&page=2&per_page=2')
        self.assertEqual(([i['tag_number'] for i in page['items']], page['meta'], page['counts']),
                         (['LATE'], {'page': 2, 'per_page': 2, 'total': 3, 'pages': 2}, counts))
        herd = self.client.get('/api/herd?q=SOON', headers=self.headers).get_json()
        self.assertEqual((len(herd['items']), herd['summary']['drying']), (1, counts))

    def test_to_dry_counts_each_listed_cow_once(self):
        self.pregnant('SOON', 70)
        self.pregnant('TODAY', 60)
        asked_about = self.pregnant('LATE', 50)  # overdue and suspected_dry: in two counts
        self.milk(asked_about, 0.5, 1, 2, 3, 4, 5)
        self.pregnant('UNDATED', None)
        self.pregnant('FAR', 200)
        self.pregnant('OTHER', 60, tenant=make_tenant(name='Other farm'))
        db.session.commit()
        to_dry = [tag for state in ('upcoming', 'due', 'overdue') for tag in self.in_state(state)]
        self.assertEqual(sorted(to_dry), ['LATE', 'SOON', 'TODAY'])
        self.assertEqual(self.board()['counts']['to_dry'], 3)
        herd = self.client.get('/api/herd?q=FAR', headers=self.headers).get_json()
        self.assertEqual(herd['summary']['drying']['to_dry'], 3)

    def test_an_unknown_state_is_refused(self):
        response = self.client.get('/api/herd/drying?state=late', headers=self.headers)
        self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'state': 'invalid'}))
