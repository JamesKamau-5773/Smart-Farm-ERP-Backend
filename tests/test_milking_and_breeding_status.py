"""Milking status and breeding status are two facts: neither hides nor changes the other."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from app import db
from app.models.livestock import AnimalTimelineEvent, BreedingLog, Cow, LactationCycle
from app.models.supply import MilkLog
from app.models.user import Role
from app.services.group_feeding_plan_service import GroupFeedingPlanService
from app.services.production_service import ProductionService
from app.utils.clock import farm_today, to_farm_date
from tests.base import BaseTestCase
from tests.factories import login_headers, make_cow


class StatusTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.today = farm_today()
        self.farmer = self.create_user(username='status_farmer', password='password', role=Role.FARMER,
                                       name='Wanjiku Kamau')
        self.headers = login_headers(self.client, username='status_farmer', password='password')

    def cow(self, tag='COW-1', status='Lactating', pregnancy_status='Pregnant', **fields):
        cow = make_cow(tenant=self.tenant, tag_number=tag, name=tag, status=status,
                       pregnancy_status=pregnancy_status, **fields)
        db.session.commit()
        return cow

    def insemination(self, cow, days_ago, status='Pending', **fields):
        day = self.today - timedelta(days=days_ago)
        log = BreedingLog(tenant_id=self.tenant.id, cow_id=cow.id, provided_by='VET',
                          external_sire_code=fields.pop('sire', 'SIRE-1'), insemination_date=day,
                          expected_calving_date=day + timedelta(days=280), status=status, **fields)
        db.session.add(log)
        db.session.commit()
        return log

    def get(self, url):
        response = self.client.get(url, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def patch_cow(self, cow, **body):
        return self.client.patch(f'/api/animals/{cow.id}', json=body, headers=self.headers)

    def post_milk(self, cow, day, session='morning'):
        return self.client.post('/api/production/yield', headers=self.headers, json={
            'cow_id': cow.id, 'amount': 6, 'session': session, 'milking_date': day.isoformat()})

    def inseminate(self, cow, day, url='/api/operations/breeding-logs'):
        response = self.client.post(url, headers=self.headers, json={
            'cow_id': cow.id, 'provided_by': 'VET', 'external_sire_code': 'SIRE-2',
            'insemination_date': day.isoformat()})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['breeding_log_id']


class TwoStatusesTests(StatusTestCase):
    def test_animal_endpoints_return_both_statuses_and_keep_the_combined_one(self):
        cow = self.cow()
        bodies = [
            self.get(f'/api/animals/{cow.id}'),
            self.get('/api/herd')['items'][0],
            self.get('/api/herd/cows')[0],
            self.patch_cow(cow, name='Same').get_json(),
        ]
        for body in bodies:
            self.assertEqual((body['milking_status'], body['breeding_status'], body['current_status']),
                             ('Lactating', 'Pregnant', 'Pregnant'))

    def test_pregnant_cow_in_milk_is_counted_listed_and_fed_as_milking(self):
        milking = self.cow('MILKING')
        self.cow('HEIFER', status='Heifer', date_of_birth=self.today - timedelta(days=700))
        self.cow('DRY', status='Dry')

        listed = self.get('/api/herd?milking_status=Lactating')
        self.assertEqual([row['id'] for row in listed['items']], [milking.id])
        self.assertEqual(listed['meta']['total'], 1)

        summary = self.get('/api/herd')['summary']
        self.assertEqual((summary['milking_count'], summary['dry_count']), (1, 1))

        plan = GroupFeedingPlanService.calculate_plan_by_group(self.tenant.id)
        counts = {row['feeding_group']: row['headcount'] for row in plan['groups']}
        self.assertEqual((counts['lactating'], counts['dry'], counts['heifer']), (1, 1, 1))

    def test_unknown_milking_status_filter_is_refused(self):
        response = self.client.get('/api/herd?milking_status=Pregnant', headers=self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['fields'], {'milking_status': 'invalid'})

    def test_days_in_milk_are_shown_for_a_pregnant_cow_in_milk(self):
        cow = self.cow(last_calving_date=self.today - timedelta(days=100))
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['days_in_milk'], 100)

    def test_saved_pregnant_milking_status_is_unknown_off_the_list_and_still_milkable(self):
        cow = self.cow(status='Pregnant')
        self.assertIsNone(self.get(f'/api/animals/{cow.id}')['milking_status'])
        self.assertEqual(self.get('/api/herd?milking_status=Lactating')['items'], [])
        self.assertEqual(self.post_milk(cow, self.today).status_code, 201)


class SavingTests(StatusTestCase):
    def test_renaming_a_pregnant_cow_changes_neither_status(self):
        cow = self.cow()
        # The current frontend sends the whole form back, the combined status included.
        for body in ({'name': 'Joyce'}, {'name': 'Joyce', 'current_status': 'Pregnant'}):
            response = self.patch_cow(cow, **body)
            self.assertEqual(response.status_code, 200, response.get_json())
            db.session.refresh(cow)
            self.assertEqual((cow.name, cow.status, cow.pregnancy_status), ('Joyce', 'Lactating', 'Pregnant'))

    def test_pregnant_is_refused_as_a_milking_status(self):
        cow = self.cow(pregnancy_status='Open')
        for field in ('milking_status', 'current_status'):
            response = self.patch_cow(cow, **{field: 'Pregnant'})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')
            self.assertEqual(response.get_json()['fields'], {field: 'invalid'})
        db.session.refresh(cow)
        self.assertEqual(cow.status, 'Lactating')

    def test_a_refused_update_saves_nothing(self):
        cow = self.cow()
        self.assertEqual(self.patch_cow(cow, name='New', milking_status='Nonsense').status_code, 400)
        db.session.expire_all()
        self.assertEqual(db.session.get(Cow, cow.id).name, 'COW-1')

    def test_add_cow_saves_the_chosen_status(self):
        for number, field, status in ((1, 'milking_status', 'Lactating'), (2, 'milking_status', 'Dry'),
                                      (3, 'milking_status', 'Heifer'), (4, 'current_status', 'Lactating')):
            response = self.client.post('/api/herd', headers=self.headers, json={
                'tag_number': f'NEW-{number}', 'date_of_birth': '2022-01-01', field: status})
            self.assertEqual(response.status_code, 201, response.get_json())
            body = response.get_json()
            self.assertEqual((body['milking_status'], body['breeding_status']), (status, 'Open'))
            self.assertEqual(db.session.get(Cow, body['id']).status, status)

    def test_add_cow_refuses_pregnant_and_a_status_her_age_contradicts(self):
        young = (self.today - timedelta(days=60)).isoformat()
        for status, born, reason in (('Pregnant', '2022-01-01', 'invalid'), ('Calf', '2022-01-01', 'age_mismatch'),
                                     ('Heifer', young, 'age_mismatch')):
            response = self.client.post('/api/herd', headers=self.headers, json={
                'tag_number': 'BAD', 'date_of_birth': born, 'milking_status': status})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json()['fields'], {'milking_status': reason})
        self.assertEqual(Cow.query.count(), 0)

    def test_calving_sets_lactating_and_ends_the_pregnancy(self):
        cow = self.cow(status='Dry', due_date=self.today)
        response = self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                                    json={'calving_date': self.today.isoformat(), 'delivery_outcome': 'Live Birth', 'create_calf': False})
        self.assertEqual(response.status_code, 201, response.get_json())
        mother = response.get_json()['mother']
        self.assertEqual((mother['milking_status'], mother['breeding_status']), ('Lactating', 'Open'))
        body = self.get(f'/api/animals/{cow.id}')
        self.assertEqual((body['milking_status'], body['breeding_status']), ('Lactating', 'Open'))


class DryMilkTests(StatusTestCase):
    def _dry_since(self, cow, days_ago):
        day = self.today - timedelta(days=days_ago)
        response = self.patch_cow(cow, milking_status='Dry', dry_date=day.isoformat())
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual((response.get_json()['milking_status'], response.get_json()['dry_date']),
                         ('Dry', day.isoformat()))
        return day

    def test_milk_is_refused_from_the_dry_date_and_accepted_before_it(self):
        cow = self.cow()
        dry_day = self._dry_since(cow, 5)
        for day in (dry_day, self.today):
            response = self.post_milk(cow, day)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.get_json()['code'], 'COW_DRY_ON_DATE')
            self.assertEqual(response.get_json()['details'], {
                'cow_id': cow.id, 'milking_date': day.isoformat(), 'dry_date': dry_day.isoformat()})
        self.assertEqual(self.post_milk(cow, dry_day - timedelta(days=1)).status_code, 201)

    def test_marking_dry_without_a_date_means_today(self):
        cow = self.cow()
        self.assertEqual(self.patch_cow(cow, milking_status='Dry').get_json()['dry_date'], self.today.isoformat())
        self.assertEqual(self.post_milk(cow, self.today).status_code, 400)
        self.assertEqual(self.post_milk(cow, self.today - timedelta(days=1)).status_code, 201)

    def test_a_late_entry_from_a_past_dry_period_is_refused_after_calving(self):
        cow = self.cow()
        dry_day = self._dry_since(cow, 30)
        calved = self.today - timedelta(days=2)
        self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                         json={'calving_date': calved.isoformat(), 'delivery_outcome': 'Live Birth', 'create_calf': False})
        self.assertEqual(self.post_milk(cow, calved - timedelta(days=1)).get_json()['code'], 'COW_DRY_ON_DATE')
        self.assertEqual(self.post_milk(cow, calved).status_code, 201)
        self.assertEqual(self.post_milk(cow, dry_day - timedelta(days=1)).status_code, 201)

    def test_a_dry_cow_with_no_known_dry_date_takes_no_milk(self):
        cow = self.cow(status='Dry')
        response = self.post_milk(cow, self.today - timedelta(days=3))
        self.assertEqual(response.get_json()['code'], 'COW_DRY_ON_DATE')
        self.assertIsNone(response.get_json()['details']['dry_date'])

    def test_whatsapp_gets_the_refusal_as_an_answer(self):
        cow = self.cow(status='Dry')
        with self.app.test_request_context():
            response, status = ProductionService.log_daily_yield(
                cow.id, 6, 'Morning', self.farmer.id, self.tenant.id, milking_date=self.today,
                source=MilkLog.SOURCE_WHATSAPP)
        self.assertEqual((status, response.get_json()['code']), (400, 'COW_DRY_ON_DATE'))

    def test_a_record_cannot_be_moved_into_the_dry_period(self):
        cow = self.cow()
        dry_day = self._dry_since(cow, 5)
        log_id = self.post_milk(cow, dry_day - timedelta(days=1)).get_json()['log_id']
        response = self.client.patch(f'/api/production/yield/{log_id}', headers=self.headers,
                                     json={'milking_date': dry_day.isoformat()})
        self.assertEqual(response.get_json()['code'], 'COW_DRY_ON_DATE')
        self.assertEqual(MilkLog.query.count(), 1)

    def test_undoing_a_mistaken_dry_mark(self):
        cow = self.cow(status='Heifer', pregnancy_status='Open')
        self._dry_since(cow, 5)
        body = self.patch_cow(cow, milking_status='Heifer').get_json()
        self.assertEqual((body['milking_status'], body['dry_date']), ('Heifer', None))
        self._dry_since(cow, 5)
        body = self.patch_cow(cow, milking_status='Lactating').get_json()
        self.assertEqual((body['milking_status'], body['dry_date']), ('Lactating', None))
        self.assertEqual(self.post_milk(cow, self.today).status_code, 201)

    def test_dry_date_rules(self):
        cow = self.cow(last_calving_date=self.today - timedelta(days=50))
        tomorrow, before_calving = self.today + timedelta(days=1), self.today - timedelta(days=51)
        for body, reason in (({'milking_status': 'Dry', 'dry_date': tomorrow.isoformat()}, 'in_future'),
                             ({'milking_status': 'Dry', 'dry_date': before_calving.isoformat()}, 'before_calving'),
                             ({'milking_status': 'Dry', 'dry_date': 'soon'}, 'invalid'),
                             ({'dry_date': self.today.isoformat()}, 'not_dry')):
            response = self.patch_cow(cow, **body)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.get_json()['fields'], {'dry_date': reason})
        self.assertEqual(LactationCycle.query.count(), 0)


class InseminationOutcomeTests(StatusTestCase):
    def test_a_new_insemination_on_a_pregnant_cow_means_served(self):
        for tag, url in (('A', '/api/operations/breeding-logs'), ('B', '/api/breeding')):
            cow = self.cow(tag, due_date=self.today)
            self.inseminate(cow, self.today, url)
            body = self.get(f'/api/animals/{cow.id}')
            self.assertEqual((body['milking_status'], body['breeding_status']), ('Lactating', 'Bred - Pending'))
            self.assertIsNone(db.session.get(Cow, cow.id).due_date)

    def test_an_older_insemination_added_late_keeps_the_pregnancy(self):
        cow = self.cow()
        self.insemination(cow, 60, status='Pregnant')
        self.inseminate(cow, self.today - timedelta(days=90))
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Pregnant')

    def test_marking_pregnant_confirms_the_latest_pending_insemination(self):
        cow = self.cow(pregnancy_status='Open')
        log = self.insemination(cow, 50)
        response = self.patch_cow(cow, breeding_status='Pregnant')
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertEqual((body['milking_status'], body['breeding_status'], body['due_date']),
                         ('Lactating', 'Pregnant', log.expected_calving_date.isoformat()))
        self.assertEqual(db.session.get(BreedingLog, log.id).status, 'Pregnant')

    def test_a_check_dated_before_the_insemination_stays_unlinked(self):
        cow = self.cow(pregnancy_status='Open')
        log = self.insemination(cow, 10)
        self.patch_cow(cow, breeding_status='Pregnant', check_date=(self.today - timedelta(days=20)).isoformat())
        self.assertEqual(db.session.get(BreedingLog, log.id).status, 'Pending')
        event = self.get(f'/api/animals/{cow.id}/events')['items'][0]
        self.assertIsNone(event['pregnancy_details']['insemination'])

    def test_a_negative_check_marks_it_unsuccessful(self):
        cow = self.cow(pregnancy_status='Open')
        log = self.insemination(cow, 50)
        self.assertEqual(self.patch_cow(cow, breeding_status='Open').get_json()['breeding_status'], 'Open')
        self.assertEqual(db.session.get(BreedingLog, log.id).status, 'Failed')

    def test_checks_recorded_on_the_insemination_itself(self):
        for tag, outcome, breeding in (('A', 'Pregnant', 'Pregnant'), ('B', 'Failed', 'Open')):
            cow = self.cow(tag, pregnancy_status=None)
            log = self.insemination(cow, 50)
            response = self.client.patch(f'/api/v1/breeding/insemination/{log.id}/outcome',
                                         headers=self.headers, json={'status': outcome})
            self.assertEqual(response.status_code, 200)
            body = self.get(f'/api/animals/{cow.id}')
            self.assertEqual((body['milking_status'], body['breeding_status']), ('Lactating', breeding))

    def test_served_cannot_be_set_by_hand_but_may_be_sent_back(self):
        cow = self.cow(pregnancy_status='Open')
        response = self.patch_cow(cow, breeding_status='Bred - Pending')
        self.assertEqual(response.get_json()['fields'], {'breeding_status': 'invalid'})
        self.insemination(cow, 5)
        self.assertEqual(self.patch_cow(cow, breeding_status='Bred - Pending').status_code, 200)
        self.assertEqual(AnimalTimelineEvent.query.count(), 0)


    def outcome(self, log, status):
        return self.client.patch(f'/api/v1/breeding/insemination/{log.id}/outcome', headers=self.headers,
                                 json={'status': status})

    def statuses(self, *logs):
        db.session.expire_all()
        return [db.session.get(BreedingLog, log.id).status for log in logs]

    def test_a_negative_check_after_confirmation_makes_the_insemination_unsuccessful(self):
        by_cow, by_log = self.cow('A'), self.cow('B')
        first, second = (self.insemination(cow, 90, status='Pregnant') for cow in (by_cow, by_log))
        self.assertEqual(self.patch_cow(by_cow, breeding_status='Open').get_json()['breeding_status'], 'Open')
        self.assertEqual(self.outcome(second, 'Failed').status_code, 200)
        self.assertEqual(self.statuses(first, second), ['Failed', 'Failed'])
        event = AnimalTimelineEvent.query.filter_by(cow_id=by_cow.id).one()
        self.assertEqual((event.event_data['breeding_log_id'], event.event_data['status']), (first.id, 'Failed'))

    def test_a_new_insemination_after_confirmation_makes_the_earlier_one_unsuccessful(self):
        for tag, url in (('A', '/api/operations/breeding-logs'), ('B', '/api/breeding')):
            cow = self.cow(tag)
            calved = self.insemination(cow, 500, status='Calved')
            confirmed = self.insemination(cow, 90, status='Pregnant')
            self.inseminate(cow, self.today, url)
            self.assertEqual(self.statuses(calved, confirmed), ['Calved', 'Failed'])
            self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Bred - Pending')
            ended = AnimalTimelineEvent.query.filter_by(cow_id=cow.id, event_type='breeding_status_update').one()
            self.assertEqual(to_farm_date(ended.event_date), self.today)

    def test_an_insemination_with_a_recorded_calving_never_changes(self):
        cow = self.cow(pregnancy_status='Open')
        calved = self.insemination(cow, 400)
        self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                         json={'calving_date': (self.today - timedelta(days=120)).isoformat(),
                               'delivery_outcome': 'Live Birth'})
        self.patch_cow(cow, breeding_status='Pregnant')
        self.patch_cow(cow, breeding_status='Open')
        refused = self.outcome(calved, 'Failed')
        self.assertEqual((refused.status_code, refused.get_json()['code']), (409, 'CONFLICT'))
        self.assertEqual(self.statuses(calved), ['Calved'])

    def test_an_outcome_on_an_older_insemination_leaves_the_current_pregnancy(self):
        cow = self.cow()
        older = self.insemination(cow, 120)
        current = self.insemination(cow, 90, status='Pregnant')
        self.outcome(older, 'Failed')
        self.assertEqual(self.statuses(older, current), ['Failed', 'Pregnant'])
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Pregnant')

    def test_saving_the_outcome_already_set_changes_nothing(self):
        for status in ('Pregnant', 'Failed', 'Calved'):
            for url in ('/api/v1/breeding/insemination/{}/outcome', '/api/breeding/{}'):
                with self.subTest(status=status, url=url):
                    cow = self.cow(f'{status}-{url[5:7]}', pregnancy_status='Open')
                    log = self.insemination(cow, 60)
                    events = AnimalTimelineEvent.query.filter_by(tenant_id=self.tenant_id, cow_id=cow.id)
                    for _ in range(2):
                        response = self.client.patch(url.format(log.id), headers=self.headers, json={'status': status})
                        self.assertEqual((response.status_code, response.get_json()['status']), (200, status))
                    self.assertEqual(events.count(), 1)

    def checks(self, cow):
        """(title, day, method) of her breeding status events, as the timeline returns them."""
        return [(row['title'], to_farm_date(datetime.fromisoformat(row['event_date'])), row['event_data'].get('confirmation_method'))
                for row in self.get(f'/api/animals/{cow.id}/events?category=Breeding')['items']
                if row['event_type'] == 'breeding_status_update']

    def test_check_details_added_later_update_the_saved_event(self):
        checked = self.today - timedelta(days=10)
        for tag, save in (
            ('LOG', lambda cow, log, **body: self.client.patch(
                f'/api/v1/breeding/insemination/{log.id}/outcome', headers=self.headers, json={'status': 'Pregnant', **body})),
            ('COW', lambda cow, log, **body: self.patch_cow(cow, breeding_status='Pregnant', **body)),
        ):
            with self.subTest(tag):
                cow = self.cow(tag, pregnancy_status='Open')
                log = self.insemination(cow, 60)
                title = 'Breeding status changed to Pregnant'
                for body, expected in (
                    ({}, (title, self.today, None)),
                    ({'confirmation_method': 'ultrasound'}, (title, self.today, 'ultrasound')),
                    ({'check_date': checked.isoformat()}, (title, checked, 'ultrasound')),
                    ({}, (title, checked, 'ultrasound')),
                ):
                    response = save(cow, log, **body)
                    self.assertEqual(response.status_code, 200, response.get_json())
                    self.assertEqual(self.checks(cow), [expected])
                event = next(row for row in self.get(f'/api/animals/{cow.id}/events')['items'] if row['pregnancy_details'])
                self.assertEqual(event['pregnancy_details']['confirmation_method'], 'ultrasound')

    def test_check_details_for_an_outcome_with_no_event_are_kept(self):
        """Confirmed by an older version or the repair script: its first event is written, once."""
        cow = self.cow()
        log = self.insemination(cow, 60, status='Pregnant')
        for method in ('palpation', 'ultrasound'):
            self.client.patch(f'/api/breeding/{log.id}', headers=self.headers, json={'status': 'Pregnant', 'confirmation_method': method})
            self.assertEqual([row[2] for row in self.checks(cow)], [method])

    def test_check_details_never_touch_a_calving(self):
        cow = self.cow()
        log = self.insemination(cow, 280, status='Pregnant')
        self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                         json={'calving_date': self.today.isoformat(), 'delivery_outcome': 'Live Birth'})
        before = self.get(f'/api/animals/{cow.id}/events')
        self.client.patch(f'/api/breeding/{log.id}', headers=self.headers, json={
            'status': 'Calved', 'check_date': '2026-11-01', 'confirmation_method': 'other'})
        self.assertEqual(self.get(f'/api/animals/{cow.id}/events'), before)

    def test_only_listed_confirmation_methods_are_accepted(self):
        cow = self.cow(pregnancy_status='Open')
        log = self.insemination(cow, 50)
        for method in ('Ultrasound', 'guess', 5, ['ultrasound']):
            response = self.patch_cow(cow, breeding_status='Pregnant', confirmation_method=method)
            self.assertEqual((response.status_code, response.get_json()['fields']),
                             (400, {'confirmation_method': 'invalid'}))
        self.assertEqual(self.statuses(log), ['Pending'])
        for method in ('ultrasound', 'palpation', 'lab_test', 'no_return_to_heat', 'other'):
            response = self.client.put(f'/api/operations/breeding-logs/{log.id}/status', headers=self.headers,
                                       json={'status': 'Pregnant', 'confirmation_method': method})
            self.assertEqual(response.status_code, 200, response.get_json())


class TimelineTests(StatusTestCase):
    def test_heat_and_calving_are_breeding_events(self):
        cow = self.cow(pregnancy_status='Open')
        self.client.post('/api/v1/breeding/heat-observations', headers=self.headers, json={
            'cow_id': cow.id, 'observed_at': f'{self.today - timedelta(days=1)}T06:00:00+03:00'})
        self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                         json={'calving_date': self.today.isoformat(), 'delivery_outcome': 'Live Birth', 'create_calf': False})
        items = self.get(f'/api/animals/{cow.id}/events?category=Breeding')['items']
        self.assertEqual({item['event_type'] for item in items}, {'heat_observation', 'calving'})
        self.assertEqual({item['category'] for item in items}, {'Breeding'})

    def test_a_birth_is_a_breeding_event(self):
        dam = self.cow()
        calf_id = self.client.post(f'/api/animals/{dam.id}/calving', headers=self.headers, json={
            'calving_date': self.today.isoformat(), 'delivery_outcome': 'Live Birth', 'calf_tag': 'CALF-1'}).get_json()['calf']['id']
        titles = {category: [row['title'] for row in self.get(f'/api/animals/{calf_id}/events?category={category}')['items']]
                  for category in ('Breeding', 'General')}
        self.assertEqual(titles, {'Breeding': ['Born / Registered'], 'General': []})

    def test_insemination_event_shows_the_live_outcome(self):
        cow = self.cow(pregnancy_status='Open')
        log_id = self.inseminate(cow, self.today - timedelta(days=50))
        event = AnimalTimelineEvent.query.filter_by(event_type='breeding').one()
        expected = (self.today + timedelta(days=230)).isoformat()
        self.assertEqual(event.description, f'Expected calving: {expected}')
        event.description = f'Status: Pending | Expected calving: {expected}'  # as older versions saved it
        db.session.commit()
        self.patch_cow(cow, breeding_status='Pregnant')

        items = {item['event_type']: item for item in self.get(f'/api/animals/{cow.id}/events')['items']}
        shown = items['breeding']
        self.assertEqual(shown['description'], f'Expected calving: {expected}')
        self.assertEqual(shown['insemination_details'], {
            'id': log_id, 'date': (self.today - timedelta(days=50)).isoformat(), 'bull_name': None,
            'straw_code': 'SIRE-2', 'outcome': 'Pregnant', 'expected_calving_date': expected})
        self.assertIsNone(items['breeding_status_update']['insemination_details'])

    def test_a_malformed_note_does_not_break_the_timeline(self):
        cow = self.cow()
        for event_data in ({'breeding_log_id': 'abc'}, {'breeding_log_id': [1]}, ['text']):
            self.client.post(f'/api/animals/{cow.id}/events', headers=self.headers,
                             json={'event_type': 'breeding', 'title': 'Note', 'event_data': event_data})
        items = self.get(f'/api/animals/{cow.id}/events')['items']
        self.assertEqual([item['insemination_details'] for item in items], [None] * 3)

    def test_a_written_breeding_note_is_returned_as_written(self):
        cow = self.cow()
        note = 'Status: Pending | my own words'
        self.client.post(f'/api/animals/{cow.id}/events', headers=self.headers,
                         json={'event_type': 'breeding', 'title': 'Note', 'description': note})
        item = self.get(f'/api/animals/{cow.id}/events')['items'][0]
        self.assertEqual((item['description'], item['insemination_details']), (note, None))

    def test_breeding_changes_are_filtered_and_counted_on_the_server(self):
        cow = self.cow(pregnancy_status='Open')
        self.insemination(cow, 50)
        self.patch_cow(cow, breeding_status='Pregnant')
        for event_type in ('general', 'medical', 'breeding', 'Breeding'):
            self.client.post(f'/api/animals/{cow.id}/events', headers=self.headers,
                             json={'event_type': event_type, 'title': event_type})

        page = self.get(f'/api/animals/{cow.id}/events?category=Breeding&per_page=1')
        self.assertEqual((len(page['items']), page['meta']['total'], page['meta']['pages']), (1, 3, 3))
        everything = self.get(f'/api/animals/{cow.id}/events')
        self.assertEqual(everything['meta']['total'], 5)
        self.assertEqual(sorted(row['category'] for row in everything['items']),
                         ['Breeding', 'Breeding', 'Breeding', 'General', 'Health'])
        for category, total in (('Health', 1), ('General', 1), ('breeding', 3), ('All', 5)):
            self.assertEqual(self.get(f'/api/animals/{cow.id}/events?category={category}')['meta']['total'], total)
        refused = self.client.get(f'/api/animals/{cow.id}/events?category=Nope', headers=self.headers)
        self.assertEqual((refused.status_code, refused.get_json()['fields']), (400, {'category': 'invalid'}))

    def test_pregnant_event_returns_its_details(self):
        cow = self.cow(pregnancy_status='Open')
        log = self.insemination(cow, 50, sire='MAPLEWOOD')
        self.client.put(f'/api/operations/breeding-logs/{log.id}/status', headers=self.headers,
                        json={'status': 'Pregnant', 'confirmation_method': 'ultrasound'})
        event = self.get(f'/api/animals/{cow.id}/events?category=Breeding')['items'][0]
        self.assertEqual(event['title'], 'Breeding status changed to Pregnant')
        self.assertEqual(event['pregnancy_details'], {
            'insemination': {'id': log.id, 'date': log.insemination_date.isoformat(),
                             'bull_name': None, 'straw_code': 'MAPLEWOOD'},
            'expected_calving_date': log.expected_calving_date.isoformat(),
            'confirmation_method': 'ultrasound',
            'recorded_by': {'id': self.farmer.id, 'name': 'Wanjiku Kamau'},
        })

    def test_what_was_not_recorded_is_null(self):
        cow = self.cow()
        db.session.add(AnimalTimelineEvent(
            tenant_id=self.tenant.id, cow_id=cow.id, event_type='breeding_status_update',
            title='Breeding status changed to Pregnant', event_data={'status': 'Pregnant'}))
        db.session.add(AnimalTimelineEvent(
            tenant_id=self.tenant.id, cow_id=cow.id, event_type='general', title='Note'))
        db.session.commit()
        details = {row['title']: row['pregnancy_details'] for row in self.get(f'/api/animals/{cow.id}/events')['items']}
        self.assertIsNone(details['Note'])
        self.assertEqual(details['Breeding status changed to Pregnant'], {
            'insemination': None, 'expected_calving_date': None, 'confirmation_method': None, 'recorded_by': None})


class ClearDryDateTests(StatusTestCase):
    def dry_cow(self, tag='DRY-1'):
        cow = self.cow(tag, pregnancy_status='Open')
        wrong = (self.today - timedelta(days=5)).isoformat()
        self.assertEqual(self.patch_cow(cow, milking_status='Dry', dry_date=wrong).get_json()['dry_date'], wrong)
        return cow

    def test_null_clears_a_wrong_date_and_she_stays_dry(self):
        for number, body in enumerate(({'dry_date': None}, {'dry_date': None, 'milking_status': 'Dry'},
                                       {'dry_date': None, 'current_status': 'Dry', 'name': 'Same'})):
            with self.subTest(body=body):
                cow = self.dry_cow(f'DRY-{number}')
                response = self.patch_cow(cow, **body)
                self.assertEqual((response.status_code, response.get_json()['milking_status'],
                                  response.get_json()['dry_date']), (200, 'Dry', None))
                self.assertIsNone(self.get(f'/api/animals/{cow.id}')['dry_date'])
                self.assertEqual(self.patch_cow(cow, **body).status_code, 200)  # nothing left to clear

    def test_null_changes_nothing_else(self):
        milking = self.cow('MILK-1', pregnancy_status='Open')
        self.assertEqual(self.patch_cow(milking, dry_date=None).get_json()['milking_status'], 'Lactating')
        dried_today = self.patch_cow(milking, milking_status='Dry', dry_date=None).get_json()
        self.assertEqual(dried_today['dry_date'], self.today.isoformat())  # as when it is left out
        dry = self.dry_cow()
        self.assertEqual(self.patch_cow(dry, name='New name').get_json()['dry_date'],
                         (self.today - timedelta(days=5)).isoformat())
        back = self.patch_cow(dry, milking_status='Lactating', dry_date=None).get_json()
        self.assertEqual(back['milking_status'], 'Lactating')


class SavedOutcomeAnswerTests(StatusTestCase):
    def test_the_answer_has_the_saved_insemination_with_its_outcome(self):
        cow = self.cow(pregnancy_status='Open')
        for method, url in (('patch', '/api/v1/breeding/insemination/{}/outcome'),
                            ('put', '/api/operations/breeding-logs/{}/status')):
            with self.subTest(url=url):
                log = self.insemination(cow, 40)
                response = getattr(self.client, method)(url.format(log.id), headers=self.headers, json={'status': 'Pregnant'})
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertEqual(response.get_json()['insemination'], {
                    'id': log.id, 'date': log.insemination_date.isoformat(), 'bull_name': None,
                    'straw_code': 'SIRE-1', 'outcome': 'Pregnant',
                    'expected_calving_date': log.expected_calving_date.isoformat()})
