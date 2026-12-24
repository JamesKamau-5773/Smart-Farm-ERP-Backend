"""The same insemination is saved once, whichever route records it, unless the repeat is confirmed."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from app import db
from app.models.finance import Transaction
from app.models.livestock import AnimalTimelineEvent, BreedingLog, SemenInventory
from app.services.insemination_duplicate_guard import InseminationDuplicateGuard
from tests.test_milking_and_breeding_status import StatusTestCase

WITH_FEE, WITHOUT_FEE = '/api/operations/breeding-logs', '/api/breeding'


class DuplicateInseminationTests(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.animal = self.cow(pregnancy_status='Open')

    def body(self, **changes):
        return {'cow_id': self.animal.id, 'provided_by': 'VET', 'external_sire_code': 'SIRE-2', 'service_fee': 1500,
                'insemination_date': self.today.isoformat(), **changes}

    def send(self, url=WITH_FEE, key=None, **changes):
        headers = {**self.headers, **({'Idempotency-Key': key} if key else {})}
        return self.client.post(url, headers=headers, json=self.body(**changes))

    def saved(self):
        db.session.expire_all()
        return ([(log.id, log.status) for log in BreedingLog.query.filter_by(tenant_id=self.tenant_id).order_by(BreedingLog.id)],
                Transaction.query.filter_by(tenant_id=self.tenant_id).count(),
                AnimalTimelineEvent.query.filter_by(tenant_id=self.tenant_id).count())

    def straw(self, code, bull='Duke', stock=5):
        straw = SemenInventory(tenant_id=self.tenant.id, bull_name=bull, straw_code=code, breed='Friesian', stock_level=stock)
        db.session.add(straw)
        db.session.commit()
        return straw

    def assert_refused(self, response, existing_id):
        body = response.get_json()
        self.assertEqual((response.status_code, body['code']), (409, 'DUPLICATE_INSEMINATION'), body)
        self.assertEqual(body['details'], {'existing_id': existing_id, 'date': self.today.isoformat()})

    def test_a_duplicate_is_refused_and_saves_nothing_on_every_route(self):
        first = self.send().get_json()['id']
        before = self.saved()
        self.assertEqual(before[:2], ([(first, 'Pending')], 1))
        for url in (WITH_FEE, WITHOUT_FEE, '/api/operations/api/breeding'):
            for changes in ({}, {'external_sire_code': ' sire-2 '}, {'confirm_repeat': 'true'}, {'is_repeat_service': True}):
                with self.subTest(url=url, changes=changes):
                    self.assert_refused(self.send(url, **changes), first)
                    self.assertEqual(self.saved(), before)

    def test_an_earlier_unsuccessful_one_still_counts(self):
        first = self.insemination(self.animal, 0, status='Failed', sire='SIRE-2')
        self.assert_refused(self.send(), first.id)

    def test_the_same_bull_is_recognised_however_it_is_named(self):
        straw, other_straw = self.straw('HF-1'), self.straw('HF-2')
        first = self.send(provided_by='FARM', semen_id=straw.id).get_json()['id']
        for changes in ({'provided_by': 'FARM', 'semen_id': straw.id}, {'provided_by': 'FARM', 'semen_id': other_straw.id},
                        {'external_sire_code': 'HF-1'}, {'external_sire_code': 'DUKE'}):
            with self.subTest(changes=changes):
                self.assert_refused(self.send(**changes), first)
        db.session.expire_all()
        self.assertEqual((straw.stock_level, other_straw.stock_level), (4, 5))

    def test_another_bull_day_or_cow_is_not_a_duplicate(self):
        self.send()
        other = self.cow('COW-2', pregnancy_status='Open')
        for changes in ({'external_sire_code': 'SIRE-3'}, {'insemination_date': '2026-01-05'}, {'cow_id': other.id}):
            with self.subTest(changes=changes):
                self.assertEqual(self.send(**changes).status_code, 201)

    def test_a_confirmed_repeat_is_saved_under_the_existing_rules(self):
        for url in (WITH_FEE, WITHOUT_FEE):
            with self.subTest(url=url):
                BreedingLog.query.filter_by(tenant_id=self.tenant_id).delete()
                db.session.commit()
                first = self.send(url).get_json()['id']
                second = self.send(url, confirm_repeat=True)
                self.assertEqual(second.status_code, 201, second.get_json())
                self.assertEqual(self.saved()[0], [(first, 'Failed'), (second.get_json()['id'], 'Pending')])

    def test_the_duplicate_answer_comes_before_the_used_heat_observation_one(self):
        heat = self.client.post('/api/v1/breeding/heat-observations', headers=self.headers, json={
            'cow_id': self.animal.id, 'observed_at': self.today.isoformat()}).get_json()['id']
        first = self.send(heat_observation_id=heat).get_json()['id']
        for url in (WITH_FEE, WITHOUT_FEE):
            self.assert_refused(self.send(url, heat_observation_id=heat), first)

    def test_a_retry_with_the_same_key_gets_the_first_answer_again(self):
        first = self.send(key='retry-1')
        again = self.send(key='retry-1')
        self.assertEqual((again.status_code, again.get_json()), (201, first.get_json()))
        self.assertEqual(again.headers['Idempotency-Replayed'], 'true')
        before = self.saved()
        for _ in range(2):
            self.assert_refused(self.send(key='retry-2'), first.get_json()['id'])
        self.assertEqual(self.saved(), before)

    def test_two_identical_requests_at_the_same_time_save_one(self):
        """Both are held just before the check, so without a lock neither would see the other."""
        for url in (WITH_FEE, WITHOUT_FEE):
            with self.subTest(url=url):
                before = self.saved()
                day = '2026-02-01' if url == WITH_FEE else '2026-02-02'
                body = self.body(insemination_date=day)
                barrier = threading.Barrier(2)
                check = InseminationDuplicateGuard.check

                def together(*args, **kwargs):
                    barrier.wait(timeout=10)
                    return check(*args, **kwargs)

                def post(_):
                    return self.app.test_client().post(url, headers=self.headers, json=body).status_code

                InseminationDuplicateGuard.check = together
                try:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        codes = sorted(pool.map(post, range(2)))
                finally:
                    InseminationDuplicateGuard.check = check
                self.assertEqual(codes, [201, 409])
                after = self.saved()
                self.assertEqual(len(after[0]) - len(before[0]), 1)
                self.assertEqual(after[1] - before[1], 1 if url == WITH_FEE else 0)

    def edit(self, log_id, **changes):
        return self.client.put(f'/api/operations/breeding-logs/{log_id}', headers=self.headers, json=self.body(**changes))

    def rows(self):
        db.session.expire_all()
        return [(log.id, log.insemination_date.isoformat(), log.external_sire_code, log.technician_name, log.status)
                for log in BreedingLog.query.filter_by(tenant_id=self.tenant_id).order_by(BreedingLog.id)]

    def test_editing_one_to_match_another_is_refused_and_changes_nothing(self):
        first = self.send().get_json()['id']
        other = self.insemination(self.animal, 0, sire='SIRE-9').id
        before = self.rows()
        self.assert_refused(self.edit(other, technician_name='Otieno'), first)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.edit(other, confirm_repeat=True).status_code, 200)
        self.assertEqual(self.rows()[1][2], 'SIRE-2')

    def test_editing_other_details_of_a_confirmed_repeat_needs_no_new_confirmation(self):
        self.send()
        second = self.send(confirm_repeat=True).get_json()['id']
        response = self.edit(second, technician_name='Otieno')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(self.rows()[1][3], 'Otieno')
