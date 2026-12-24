"""One milk record per cow, milking date and session, however it is saved or edited."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock

from app import db
from app.models.messaging import ChatSession
from app.models.supply import MilkLog
from app.repositories.cow_repo import CowRepository
from app.services import whatsapp_command_router
from app.services.milk_duplicate_report import duplicate_sets
from app.utils.clock import farm_timestamp_for
from tests.factories import login_headers, make_milk_log
from tests.farm_moments import FARM_DAY, NAIROBI_0130, at_farm_moment
from tests.test_milking_and_breeding_status import StatusTestCase

RECORD_ROUTES = ('/api/production/yield', '/api/operations/api/production/yield', '/api/operations/cows/{cow}/milk',
                 '/api/operations/livestock/{cow}/milk', '/api/operations/api/lab/entries',
                 '/api/operations/api/clerk/entries')


class OneMilkRecordTests(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.animal = self.cow()
        self.animal_id = self.animal.id
        self.day = self.today - timedelta(days=2)

    def record(self, url='/api/production/yield', key=None, client=None, **changes):
        body = {'cow_id': self.animal_id, 'amount': 6, 'session': 'Morning', 'milking_date': self.day.isoformat(), **changes}
        headers = {**self.headers, **({'Idempotency-Key': key} if key else {})}
        return (client or self.client).post(url.format(cow=self.animal_id), headers=headers, json=body)

    def edit(self, log_id, key=None, client=None, **body):
        headers = {**self.headers, **({'Idempotency-Key': key} if key else {})}
        return (client or self.client).patch(f'/api/production/yield/{log_id}', headers=headers, json=body)

    def records(self):
        db.session.expire_all()
        return [(log.id, float(log.amount_liters), log.session, log.timestamp)
                for log in MilkLog.query.filter_by(tenant_id=self.tenant_id).order_by(MilkLog.id)]

    def assert_duplicate(self, response, existing_id):
        body = response.get_json()
        self.assertEqual((response.status_code, body.get('code'), body.get('existing_log_id')),
                         (409, 'DUPLICATE_MILK_ENTRY', existing_id), body)

    def together(self, *calls):
        """Runs the requests at once, each held just before it locks the cow."""
        barrier, lock, seen = threading.Barrier(len(calls)), CowRepository.lock, threading.local()

        def held(*args):
            if not getattr(seen, 'waited', False):
                seen.waited = True
                barrier.wait(timeout=10)
            return lock(*args)

        with mock.patch.object(CowRepository, 'lock', held), ThreadPoolExecutor(len(calls)) as pool:
            return sorted(pool.map(lambda call: call(self.app.test_client()).status_code, calls))

    def test_every_route_needs_the_milking_date(self):
        for url in RECORD_ROUTES:
            for value in (None, ''):
                with self.subTest(url=url, value=value):
                    response = self.record(url, milking_date=value)
                    self.assertEqual((response.status_code, response.get_json()['code'], response.get_json()['fields']),
                                     (400, 'VALIDATION_ERROR', {'milking_date': 'required'}))
        self.assertEqual(self.records(), [])

    def assert_in_future(self, response):
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body.get('fields')),
                         (400, 'VALIDATION_ERROR', {'milking_date': 'in_future'}), body)

    def test_every_route_refuses_a_future_milking_date(self):
        tomorrow = (self.today + timedelta(days=1)).isoformat()
        for url in RECORD_ROUTES:
            with self.subTest(url=url):
                self.assert_in_future(self.record(url, milking_date=tomorrow))
        self.assertEqual(self.records(), [])
        log_id = self.record().get_json()['id']
        before = self.records()
        self.assert_in_future(self.edit(log_id, milking_date=tomorrow, amount=9))
        self.assertEqual(self.records(), before)

    def test_today_is_the_day_in_nairobi(self):
        """01:30 on 4 December in Nairobi is still 3 December in UTC."""
        with at_farm_moment(NAIROBI_0130):
            self.headers = login_headers(self.client, username='status_farmer', password='password')
            saved = self.record(milking_date=FARM_DAY.isoformat())
            self.assertEqual(saved.status_code, 201, saved.get_json())
            self.assert_in_future(self.record(milking_date=(FARM_DAY + timedelta(days=1)).isoformat()))

    def test_every_route_refuses_the_same_milking(self):
        first = self.record().get_json()['id']
        for url in RECORD_ROUTES:
            with self.subTest(url=url):
                self.assert_duplicate(self.record(url, amount=9), first)
        self.assertEqual(len(self.records()), 1)

    def test_an_offline_entry_sent_again_on_a_later_day_is_a_duplicate(self):
        first = self.record(key='offline-1').get_json()['id']
        with at_farm_moment(farm_timestamp_for(self.today + timedelta(days=3))):
            self.headers = login_headers(self.client, username='status_farmer', password='password')
            self.assert_duplicate(self.record(key='offline-2'), first)
        self.assertEqual(len(self.records()), 1)

    def test_simultaneous_saves_store_one(self):
        self.assertEqual(self.together(*[lambda client, n=n: self.record(key=f'k{n}', client=client) for n in range(2)]),
                         [201, 409])
        self.assertEqual(len(self.records()), 1)

    def test_simultaneous_edits_onto_one_session_move_one(self):
        morning, evening = (self.record(session=session).get_json()['id'] for session in ('Morning', 'Evening'))
        self.assertEqual(self.together(lambda client: self.edit(morning, client=client, session='Midday'),
                                       lambda client: self.edit(evening, client=client, session='Midday')), [200, 409])
        self.assertEqual([row[2] for row in self.records()].count('Midday'), 1)

    def test_moving_onto_a_taken_session_changes_nothing(self):
        morning = self.record().get_json()['id']
        evening = self.record(session='Evening').get_json()['id']
        day_before = self.record(milking_date=(self.day - timedelta(days=1)).isoformat()).get_json()['id']
        before = self.records()
        self.assert_duplicate(self.edit(evening, key='edit-1', session='morning', amount=3), morning)
        self.assert_duplicate(self.edit(day_before, key='edit-2', milking_date=self.day.isoformat(), amount=3), morning)
        self.assertEqual(self.records(), before)

    def test_an_invalid_edit_saves_none_of_its_fields(self):
        """With an Idempotency-Key the refusal itself is committed, so nothing may be half done."""
        log_id = self.record().get_json()['id']
        before = self.records()
        self.assertEqual(self.edit(log_id, key='edit-3', amount=3, session='night').status_code, 400)
        self.assertEqual(self.records(), before)

    def test_an_existing_duplicate_can_still_be_corrected(self):
        logs = [make_milk_log(tenant=self.tenant, cow_id=self.animal_id, amount_liters=5) for _ in range(2)]
        db.session.commit()
        self.assertEqual(self.edit(logs[1].id, amount=7, session='Morning').status_code, 200)
        self.assertEqual(self.edit(logs[1].id, session='Evening').status_code, 200)

    def test_a_deleted_record_does_not_block_a_new_one(self):
        log_id = self.record().get_json()['id']
        self.client.delete(f'/api/production/yield/{log_id}', headers=self.headers)
        self.assertEqual(self.record().status_code, 201)

    def test_a_batch_is_one_request_per_cow_so_a_duplicate_stops_only_itself(self):
        """The contract today: there is no batch route; the batch form sends one request per cow."""
        others = [self.cow(f'OTHER-{n}').id for n in range(2)]
        first = self.record(cow_id=others[0]).get_json()['id']
        answers = [self.record(cow_id=cow_id, key=f'batch-{cow_id}') for cow_id in (self.animal_id, *others)]
        self.assertEqual([answer.status_code for answer in answers], [201, 409, 201])
        self.assert_duplicate(answers[1], first)

    def test_whatsapp_records_the_day_of_the_milk_message_and_gets_the_refusal(self):
        chat = ChatSession(wa_id='254700000001', tenant_id=self.tenant_id, user_id=self.farmer.id)
        replies = []
        for _ in range(2):
            chat.payload_context = {'cow_id': self.animal_id, 'tag_number': 'COW-1', 'session': 'Morning', 'amount': 5,
                                    'milking_date': self.day.isoformat()}
            db.session.add(chat)
            db.session.commit()
            reply = whatsapp_command_router._handle_awaiting_confirm(
                chat, self.farmer, whatsapp_command_router.CommandId.CONFIRM_YES, {})
            replies.append(reply['text']['body'])
        self.assertIn('Logged 5L', replies[0])
        self.assertIn('already recorded', replies[1])
        rows = self.get('/api/production/yield')['items']
        self.assertEqual([(row['milkingDate'], row['recorded_via']) for row in rows], [(self.day.isoformat(), 'whatsapp')])

    def test_the_report_lists_duplicate_sets_and_nothing_else(self):
        self.record(session='Evening')
        logs = [make_milk_log(tenant=self.tenant, cow_id=self.animal_id, amount_liters=litres, session_name=session)
                for litres, session in ((5, 'Morning'), (7, ' morning'))]
        db.session.commit()
        [found] = duplicate_sets()
        self.assertEqual((found.tenant_id, found.farm, found.cow_id, found.milking_date, found.session),
                         (self.tenant_id, 'Default Tenant', self.animal_id, self.today, 'Morning'))
        self.assertEqual([(record.id, float(record.litres)) for record in found.records],
                         [(logs[0].id, 5.0), (logs[1].id, 7.0)])
        self.assertEqual(duplicate_sets(tenant_id=self.tenant_id + 1), [])
