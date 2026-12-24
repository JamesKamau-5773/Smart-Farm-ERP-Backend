"""Undoing a calving recorded by mistake: what it restores, when it refuses, and that it is all or nothing."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from unittest.mock import patch

from app import db
from app.models.calving import CalvingRecord
from app.models.genetics import GeneticProfile, GeneticTraitDefinition, GeneticTraitScore
from app.models.livestock import AnimalTimelineEvent, BreedingLog, Cow, HeatObservation, LactationCycle, VetVisit
from app.models.supply import MilkDisposition
from app.models.user import Role
from app.repositories.animal_economics_repo import AnimalEconomicsRepository
from app.services.animal_archive_service import AnimalArchiveService
from app.services.status_repair_service import StatusRepairService
from app.utils.clock import farm_timezone, utc_now
from tests.factories import login_headers, make_cow, make_milk_log, make_tenant
from tests.test_milking_and_breeding_status import StatusTestCase


class CalvingUndoTestCase(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.day = self.today - timedelta(days=10)
        self.mother = self.cow('MAMA', status='Heifer', pregnancy_status='Open',
                               date_of_birth=self.today - timedelta(days=1500))

    # -- recording -------------------------------------------------------------------------

    def calve(self, day=None, mother=None, **body):
        response = self.client.post(f'/api/animals/{(mother or self.mother).id}/calving', headers=self.headers,
                                    json={'calving_date': (day or self.day).isoformat(),
                                          'delivery_outcome': 'Live Birth', **body})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['event']['id']

    def confirmed_insemination(self):
        log = self.insemination(self.mother, 290)
        response = self.patch_cow(self.mother, breeding_status='Pregnant')
        self.assertEqual(response.status_code, 200, response.get_json())
        return log

    def forget_saved_state(self):
        """The calving as an older version saved it: no record of the mother's earlier state."""
        CalvingRecord.query.delete()
        db.session.commit()

    # -- undoing ---------------------------------------------------------------------------

    def undo(self, calving_id, mother=None, headers=None, **body):
        return self.client.post(f'/api/animals/{(mother or self.mother).id}/calvings/{calving_id}/undo',
                                headers=headers or self.headers, json={'reason': 'Wrong cow', **body})

    def undone(self, calving_id, **body):
        response = self.undo(calving_id, **body)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def details(self, calving_id, headers=None):
        rows = self.client.get(f'/api/animals/{self.mother.id}/events', headers=headers or self.headers).get_json()
        return next(row for row in rows['items'] if row['id'] == calving_id)['calving_details']

    def calf(self, tag='CALF-1'):
        return Cow.query.filter(Cow.tag_number.like(f'{tag}%'), Cow.tenant_id == self.tenant_id).one()

    def everything(self):
        """Every row an undo may write to."""
        db.session.rollback()
        db.session.expire_all()
        models = (Cow, BreedingLog, LactationCycle, AnimalTimelineEvent, CalvingRecord)
        return [[{c.name: getattr(row, c.name) for c in model.__table__.columns}
                 for row in model.query.order_by(model.id)] for model in models]

    def assert_blocked(self, calving_id, *codes, in_timeline=True, **body):
        before = self.everything()
        if in_timeline:
            details = self.details(calving_id)
            self.assertEqual((details['can_undo'], details['blocked_by']), (False, list(codes)))
        response = self.undo(calving_id, **body)
        self.assertEqual(response.status_code, 409, response.get_json())
        self.assertEqual(response.get_json()['code'], 'CALVING_UNDO_BLOCKED')
        self.assertEqual(response.get_json()['details'], {'blocked_by': list(codes)})
        self.assertEqual(self.everything(), before)


class UndoRestoresTests(CalvingUndoTestCase):
    def herd_view(self):
        record = self.get(f'/api/animals/{self.mother.id}')
        herd = self.get('/api/herd')
        row = next(row for row in herd['items'] if row['id'] == self.mother.id)
        summary = {k: v for k, v in herd['summary'].items() if k != 'last_updated'}
        return record, {k: v for k, v in row.items() if k != 'updatedAt'}, summary

    def test_a_dry_pregnant_cow_is_as_she_was_and_the_counts_too(self):
        earlier = self.calve(self.today - timedelta(days=400))
        dried = (self.today - timedelta(days=70)).isoformat()
        self.patch_cow(self.mother, milking_status='Dry', dry_date=dried)
        log = self.confirmed_insemination()
        before, due_date = self.herd_view(), self.mother.due_date
        self.assertEqual((before[0]['dry_date'], before[0]['breeding_status']), (dried, 'Pregnant'))

        calving = self.calve(calf_tag='CALF-1')
        self.assertEqual(db.session.get(BreedingLog, log.id).status, 'Calved')
        body = self.undone(calving)

        self.assertEqual(self.herd_view(), before)
        db.session.expire_all()
        self.assertEqual((log.status, self.mother.due_date), ('Pregnant', due_date))
        active = LactationCycle.query.filter_by(cow_id=self.mother.id, is_active=True).one()
        self.assertEqual(active.actual_calving_date, self.today - timedelta(days=400))
        self.assertEqual(body['mother']['milking_status'], 'Dry')
        self.assertTrue(self.details(earlier)['can_undo'] is False)  # she was inseminated since
        self.assertEqual(self.details(earlier)['blocked_by'], ['later_breeding'])

    def test_a_heifer_is_a_heifer_again_everywhere(self):
        calving = self.calve()
        self.undone(calving)
        record = self.get(f'/api/animals/{self.mother.id}')
        self.assertEqual((record['milking_status'], record['last_calving_date'], record['days_in_milk'],
                          record['days_open'], record['has_calved']), ('Heifer', None, None, None, None))
        self.assertIsNone(self.get('/api/herd')['summary']['latest_calved'])
        self.assertIsNone(AnimalEconomicsRepository.get_first_calving_date(cow_id=self.mother.id))
        self.assertEqual(StatusRepairService.findings(cow_ids=[self.mother.id]), [])

    def test_an_unknown_milking_status_is_unknown_again(self):
        added = self.client.post('/api/herd', headers=self.headers, json={
            'tag_number': 'BOUGHT', 'date_of_birth': '2020-01-01', 'has_calved': True}).get_json()
        cow = db.session.get(Cow, added['id'])
        calving = self.calve(mother=cow)
        self.assertEqual(self.undo(calving, mother=cow).status_code, 200)
        record = self.get(f'/api/animals/{cow.id}')
        self.assertEqual((record['milking_status'], record['has_calved']), (None, True))

    def test_an_insemination_still_waiting_for_its_check_waits_again(self):
        log = self.insemination(self.mother, 290)
        calving = self.calve()
        with patch('app.services.calving_undo_service.BreedingReminderService.schedule') as schedule:
            self.undone(calving)
        db.session.expire_all()
        self.assertEqual(log.status, 'Pending')
        self.assertEqual(self.get(f'/api/animals/{self.mother.id}')['breeding_status'], 'Bred - Pending')
        self.assertEqual([call.args[0].id for call in schedule.call_args_list], [log.id])

    def test_twins_are_archived_together_and_keep_their_records(self):
        calving = self.calve(calf_tag='CALF-1', calf_name='One')
        self.client.post('/api/herd', headers=self.headers, json={
            'tag_number': 'CALF-2', 'date_of_birth': self.day.isoformat(), 'dam_id': self.mother.id})
        calves = [{'id': self.calf('CALF-1').id, 'name': 'One', 'tag': 'CALF-1', 'sex': None,
                   'delivery_outcome': 'Live Birth'},
                  {'id': self.calf('CALF-2').id, 'name': None, 'tag': 'CALF-2', 'sex': None, 'delivery_outcome': None}]
        self.assertEqual(self.details(calving)['calves'], calves)
        self.assertEqual(self.get('/api/herd')['summary']['total_count'], 3)
        self.undone(calving)
        self.assertEqual(self.get('/api/herd')['summary']['total_count'], 1)
        db.session.expire_all()
        self.assertEqual([self.calf(tag).is_active for tag in ('CALF-1', 'CALF-2')], [False, False])
        self.assertEqual(self.details(calving)['calves'], calves)
        self.assertEqual(AnimalTimelineEvent.query.filter_by(event_type='birth').count(), 1)

    def test_twins_recorded_as_two_calvings_are_undone_latest_first(self):
        first, second = self.calve(calf_tag='CALF-1'), self.calve(calf_tag='CALF-2')
        self.assert_blocked(first, 'later_breeding')
        self.undone(second)
        self.assertTrue(self.calf('CALF-1').is_active)
        self.undone(first)
        self.assertEqual(self.get(f'/api/animals/{self.mother.id}')['milking_status'], 'Heifer')

    def test_the_event_stays_marked_undone(self):
        calving = self.calve()
        self.assertEqual(self.details(calving), {
            'calving_id': calving, 'date': self.day.isoformat(), 'calves': [], 'can_undo': True, 'blocked_by': [],
            'needs_milking_status': False, 'undone': None})
        body = self.undone(calving, reason='  Wrong cow  ')
        details = self.details(calving)
        self.assertEqual(body['calving'], details)
        self.assertEqual((details['can_undo'], details['blocked_by'], details['needs_milking_status']),
                         (False, [], False))
        self.assertEqual((details['undone']['by_name'], details['undone']['reason']), ('Wanjiku Kamau', 'Wrong cow'))
        self.assertEqual(datetime.fromisoformat(details['undone']['at']).astimezone(farm_timezone()).date(), self.today)

    def test_each_calf_has_its_sex_and_delivery_outcome(self):
        calving = self.calve(calf_tag='CALF-1', calf_sex='female', delivery_outcome='Assisted')
        twin = make_cow(tenant=self.tenant, tag_number='TWIN', date_of_birth=self.day, dam_id=self.mother.id)
        db.session.commit()
        facts = {calf['id']: (calf['sex'], calf['delivery_outcome']) for calf in self.details(calving)['calves']}
        self.assertEqual(facts, {self.calf().id: ('Female', 'Assisted'), twin.id: (None, None)})

    def test_a_twin_has_its_own_facts(self):
        """Its birth event says what it is; the calving only speaks for the calf registered with it."""
        calving = self.calve(calf_tag='CALF-1', calf_sex='Female')
        twin = make_cow(tenant=self.tenant, tag_number='TWIN', date_of_birth=self.day, dam_id=self.mother.id)
        db.session.add(AnimalTimelineEvent(
            tenant_id=self.tenant_id, cow_id=twin.id, event_type='birth', title='Born', event_date=utc_now(),
            event_data={'gender': 'Male', 'delivery_outcome': 'Assisted'}))
        db.session.commit()
        facts = {calf['id']: (calf['sex'], calf['delivery_outcome']) for calf in self.details(calving)['calves']}
        self.assertEqual(facts, {self.calf().id: ('Female', 'Live Birth'), twin.id: ('Male', 'Assisted')})

    def test_a_calving_saved_without_them_gives_null(self):
        calving = self.calve(calf_tag='CALF-1', calf_sex='Female')
        calf_id = self.calf().id
        for event in AnimalTimelineEvent.query.filter(AnimalTimelineEvent.event_type.in_(('calving', 'birth'))):
            event.event_data = {'calf_id': calf_id} if event.event_type == 'calving' else {'gender': 3}
        db.session.commit()
        [calf] = self.details(calving)['calves']
        self.assertEqual((calf['sex'], calf['delivery_outcome']), (None, None))

    def test_an_undone_calving_still_shows_them(self):
        calving = self.calve(calf_tag='CALF-1', calf_sex='Male')
        [calf] = self.undone(calving)['calving']['calves']
        self.assertEqual((calf['sex'], calf['delivery_outcome']), ('Male', 'Live Birth'))

    def test_a_calf_of_a_dam_without_name_or_breed_has_no_invented_ones(self):
        self.mother.name = self.mother.breed_status = None
        db.session.commit()
        self.calve(calf_tag='CALF-1')
        calf = self.calf()
        self.assertEqual((calf.name, calf.breed_status), (None, None))
        birth = AnimalTimelineEvent.query.filter_by(cow_id=calf.id, event_type='birth').one()
        self.assertEqual(birth.description, 'Born to dam MAMA. Delivery: Live Birth.')

    def test_other_events_have_no_calving_details(self):
        self.client.post(f'/api/animals/{self.mother.id}/events', headers=self.headers, json={'title': 'Note'})
        self.assertIsNone(self.get(f'/api/animals/{self.mother.id}/events')['items'][0]['calving_details'])

    def test_the_right_calving_can_be_recorded_afterwards_with_the_same_tag(self):
        self.undone(self.calve(calf_tag='CALF-1'))
        again = self.calve(self.today - timedelta(days=5), calf_tag='CALF-1')
        record = self.get(f'/api/animals/{self.mother.id}')
        self.assertEqual((record['last_calving_date'], record['days_in_milk']),
                         ((self.today - timedelta(days=5)).isoformat(), 5))
        self.assertTrue(self.details(again)['can_undo'])
        cycle = LactationCycle.query.filter_by(cow_id=self.mother.id, is_active=True).one()
        self.assertEqual(cycle.cycle_number, 1)

    def test_an_undone_calf_leaves_the_genetic_progress_report(self):
        trait = GeneticTraitDefinition.query.filter_by(name='milk_volume').first()
        if trait is None:
            trait = GeneticTraitDefinition(name='milk_volume', display_name='Milk', category='PRODUCTION', unit='kg')
            db.session.add(trait)
        profile = GeneticProfile(cow_id=self.mother.id, tenant_id=self.tenant_id)
        db.session.add(profile)
        db.session.flush()
        db.session.add(GeneticTraitScore(profile_id=profile.id, trait_definition_id=trait.id, value=100, reliability=50,
                                         scored_source=GeneticTraitScore.SCORED_SOURCE_SYSTEM))
        db.session.commit()
        calving = self.calve(calf_tag='CALF-1', sire_pta_scores={'milk_volume': 300.0})
        pairs = lambda: self.get('/api/herd/genetic-progress')['meta']['pair_count']
        self.assertEqual(pairs(), 1)
        self.undone(calving)  # the projected scores came with the calving: they do not block it
        self.assertEqual(pairs(), 0)


class StateNeverSavedTests(CalvingUndoTestCase):
    """Calvings recorded before the mother's state was kept."""

    def test_the_milking_status_must_be_given(self):
        log = self.confirmed_insemination()
        calving = self.calve(calf_tag='CALF-1')
        self.forget_saved_state()
        self.assertTrue(self.details(calving)['needs_milking_status'])
        before = self.everything()
        for body, fields in (({}, {'milking_status': 'required'}), ({'milking_status': 'Pregnant'}, {'milking_status': 'invalid'}),
                             ({'milking_status': 'Calf'}, {'milking_status': 'age_mismatch'}),
                             ({'milking_status': 'Heifer', 'dry_date': self.day.isoformat()}, {'dry_date': 'not_dry'})):
            with self.subTest(body=body):
                response = self.undo(calving, **body)
                self.assertEqual((response.status_code, response.get_json()['fields']), (400, fields))
                self.assertEqual(self.everything(), before)

        self.undone(calving, milking_status='Heifer')
        record = self.get(f'/api/animals/{self.mother.id}')
        self.assertEqual((record['milking_status'], record['breeding_status'], record['last_calving_date']),
                         ('Heifer', 'Pregnant', None))
        db.session.expire_all()
        self.assertEqual((log.status, self.mother.due_date), ('Pregnant', log.expected_calving_date))
        self.assertFalse(self.calf().is_active)

    def test_her_earlier_calving_is_her_last_one_again(self):
        self.calve(self.today - timedelta(days=400))
        calving = self.calve()
        self.forget_saved_state()
        self.assertEqual(self.undo(calving, milking_status='Heifer').get_json()['fields'], {'milking_status': 'has_calved'})
        dried = (self.today - timedelta(days=60)).isoformat()
        self.undone(calving, milking_status='Dry', dry_date=dried)
        record = self.get(f'/api/animals/{self.mother.id}')
        self.assertEqual((record['milking_status'], record['dry_date'], record['last_calving_date']),
                         ('Dry', dried, (self.today - timedelta(days=400)).isoformat()))

    def test_milk_since_allows_only_lactating(self):
        calving = self.calve()
        self.forget_saved_state()
        self.assertEqual(self.post_milk(self.mother, self.today).status_code, 201)
        self.assert_blocked(calving, 'later_milk', in_timeline=False, milking_status='Dry')
        self.undone(calving, milking_status='Lactating')


class RefusedTests(CalvingUndoTestCase):
    def at_noon(self, day):
        return datetime.combine(day, time(12), tzinfo=farm_timezone())

    def test_calf_has_records(self):
        calving = self.calve(calf_tag='CALF-1')
        calf = self.calf()
        vet = self.create_user(username='vet', password='password', role=Role.VET)
        records = {
            'milk feeding': lambda: MilkDisposition(tenant_id=self.tenant_id, disposition_type='CALF_FEED', liters=2,
                                                    disposition_date=self.today, calf_id=calf.id, recorded_by=vet.id),
            'vet visit': lambda: VetVisit(tenant_id=self.tenant_id, animal_id=calf.id, vet_id=vet.id,
                                          visit_date=self.today, reason_for_visit='Cough'),
            'note': lambda: AnimalTimelineEvent(tenant_id=self.tenant_id, cow_id=calf.id, event_type='health', title='Cough'),
        }
        for name, make in records.items():
            with self.subTest(name):
                record = make()
                db.session.add(record)
                db.session.commit()
                self.assert_blocked(calving, 'calf_has_records')
                db.session.delete(db.session.merge(record))
                db.session.commit()
        self.undone(calving)

    def test_calf_left_the_herd(self):
        calving = self.calve(calf_tag='CALF-1')
        calf = self.calf()
        for status in ('Sold', 'Died'):
            calf.status = status
            db.session.commit()
            self.assert_blocked(calving, 'calf_left_herd')
        calf.status = 'Calf'
        db.session.commit()
        self.client.delete(f'/api/animals/{calf.id}', headers=self.headers)
        self.assert_blocked(calving, 'calf_left_herd')

    def test_later_heat(self):
        calving = self.calve()
        heat = {'cow_id': self.mother.id, 'observed_at': self.at_noon(self.today - timedelta(days=1)).isoformat()}
        self.assertEqual(self.client.post('/api/v1/breeding/heat-observations', headers=self.headers, json=heat).status_code, 201)
        self.assert_blocked(calving, 'later_breeding')

    def test_a_heat_before_the_calving_does_not_count(self):
        db.session.add(HeatObservation(
            tenant_id=self.tenant_id, cow_id=self.mother.id, observed_at=self.at_noon(self.day), next_window_start=self.day,
            next_window_end=self.day))
        db.session.commit()
        self.undone(self.calve())

    def test_later_insemination(self):
        calving = self.calve()
        self.inseminate(self.mother, self.today)
        self.assert_blocked(calving, 'later_breeding')

    def test_an_earlier_insemination_added_since(self):
        calving = self.calve()
        self.inseminate(self.mother, self.day - timedelta(days=3))
        self.assert_blocked(calving, 'later_breeding')

    def test_marked_pregnant_since(self):
        calving = self.calve()
        self.patch_cow(self.mother, breeding_status='Pregnant')
        self.assert_blocked(calving, 'later_breeding')

    def test_milk_since_when_she_was_not_in_milk(self):
        calving = self.calve()
        self.assertEqual(self.post_milk(self.mother, self.day).status_code, 201)
        self.assert_blocked(calving, 'later_milk')

    def test_milk_since_when_she_was_already_in_milk(self):
        self.patch_cow(self.mother, milking_status='Lactating')
        calving = self.calve()
        self.post_milk(self.mother, self.today)
        self.undone(calving)

    def test_every_reason_is_given_at_once(self):
        calving = self.calve(calf_tag='CALF-1')
        make_milk_log(tenant=self.tenant, cow_id=self.calf().id, amount_liters=1)
        self.post_milk(self.mother, self.today)
        self.inseminate(self.mother, self.today)
        self.assert_blocked(calving, 'calf_has_records', 'later_breeding', 'later_milk')

    def test_a_failure_halfway_changes_nothing(self):
        self.confirmed_insemination()
        calving = self.calve(calf_tag='CALF-1')
        self.client.post('/api/herd', headers=self.headers, json={
            'tag_number': 'CALF-2', 'date_of_birth': self.day.isoformat(), 'dam_id': self.mother.id})
        before, archive = self.everything(), AnimalArchiveService.archive

        def fail_on_the_second(cow):
            if cow.tag_number == 'CALF-2':
                raise RuntimeError('database went away')
            archive(cow)
            db.session.flush()

        with patch.object(AnimalArchiveService, 'archive', side_effect=fail_on_the_second):
            response = self.undo(calving)
        self.assertEqual((response.status_code, response.get_json()['code']), (500, 'INTERNAL_ERROR'))
        self.assertEqual(self.everything(), before)
        self.undone(calving)

    def test_a_second_undo(self):
        calving = self.calve()
        self.undone(calving)
        before = self.everything()
        response = self.undo(calving)
        self.assertEqual((response.status_code, response.get_json()['code']), (409, 'CONFLICT'))
        self.assertEqual(self.everything(), before)

    def test_reason_is_required(self):
        calving = self.calve()
        for reason, why in ((None, 'required'), ('  ', 'required'), (5, 'invalid'), ('x' * 201, 'too_long')):
            with self.subTest(reason=reason):
                response = self.undo(calving, reason=reason)
                self.assertEqual((response.status_code, response.get_json()['code'], response.get_json()['fields']),
                                 (400, 'VALIDATION_ERROR', {'reason': why}))

    def test_not_a_calving_of_this_cow_or_farm(self):
        calving = self.calve()
        self.assertEqual(self.undo(calving, mother=self.cow('OTHER')).status_code, 404)
        note = self.client.post(f'/api/animals/{self.mother.id}/events', headers=self.headers, json={'title': 'Note'})
        self.assertEqual(self.undo(note.get_json()['id']).status_code, 404)
        neighbour = make_tenant(name='Neighbour')
        self.create_user(username='neighbour', password='password', role=Role.FARMER, tenant=neighbour)
        before = self.everything()
        response = self.undo(calving, headers=login_headers(self.client, username='neighbour', password='password'))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.everything(), before)

    def test_only_who_may_archive_an_animal(self):
        calving = self.calve()
        self.create_user(username='hand', password='password', role=Role.CUSTOMER)
        hand = db.session.query(type(self.farmer)).filter_by(username='hand').one()
        hand.page_access = []
        db.session.commit()
        vet = self.create_user(username='vet', password='password', role=Role.VET)
        vet.page_access = ['breeding', 'medical']
        db.session.commit()
        client = self.app.test_client(use_cookies=False)
        for username in ('hand', 'vet'):
            headers = login_headers(client, username=username, password='password')
            url = f'/api/animals/{self.mother.id}/calvings/{calving}/undo'
            self.assertEqual(client.post(url, headers=headers, json={'reason': 'x'}).status_code, 403)
            self.assertEqual(client.delete(f'/api/animals/{self.mother.id}', headers=headers).status_code, 403)


class CorrectedCalvedInseminationTests(CalvingUndoTestCase):
    def outcome(self, log, status):
        return self.client.patch(f'/api/v1/breeding/insemination/{log.id}/outcome', headers=self.headers,
                                 json={'status': status})

    def test_marked_calved_by_mistake_with_no_calving_recorded(self):
        for status, breeding in (('Pregnant', 'Pregnant'), ('Failed', 'Open')):
            with self.subTest(status):
                cow = self.cow(status, status='Heifer', pregnancy_status='Open')
                log = self.insemination(cow, 285)
                self.assertEqual(self.outcome(log, 'Calved').status_code, 200)
                self.assertEqual(self.get(f'/api/animals/{cow.id}')['last_calving_date'], self.today.isoformat())
                self.assertEqual(self.outcome(log, status).status_code, 200)
                record = self.get(f'/api/animals/{cow.id}')
                self.assertEqual((record['breeding_status'], record['last_calving_date']), (breeding, None))
                self.assertEqual(self.patch_cow(cow, milking_status='Heifer').status_code, 200)

    def test_a_last_calving_date_known_before_stays(self):
        self.mother.last_calving_date = self.today - timedelta(days=700)
        log = self.insemination(self.mother, 285)
        self.outcome(log, 'Calved')
        self.outcome(log, 'Failed')
        self.assertEqual(self.get(f'/api/animals/{self.mother.id}')['last_calving_date'],
                         (self.today - timedelta(days=700)).isoformat())

    def test_back_to_pending_is_refused(self):
        log = self.insemination(self.mother, 285, status='Calved')
        response = self.client.put(f'/api/operations/breeding-logs/{log.id}/status', headers=self.headers,
                                   json={'status': 'Pending'})
        self.assertEqual((response.status_code, response.get_json()['code']), (409, 'CONFLICT'))

    def test_with_a_calving_recorded_it_is_refused_until_the_calving_is_undone(self):
        log = self.insemination(self.mother, 290)
        calving = self.calve()
        for status in ('Pregnant', 'Failed'):
            response = self.outcome(log, status)
            self.assertEqual((response.status_code, response.get_json()['code']), (409, 'CONFLICT'))
        self.undone(calving)
        self.assertEqual(self.outcome(log, 'Failed').status_code, 200)

    def test_a_calving_recorded_after_marking_calved_counts_too(self):
        log = self.insemination(self.mother, 290)
        self.outcome(log, 'Calved')
        calving = self.calve()
        self.assertEqual(self.outcome(log, 'Failed').status_code, 409)
        self.undone(calving)
        self.assertEqual(self.outcome(log, 'Failed').status_code, 200)

    def test_an_old_one_changes_history_only(self):
        old = self.insemination(self.mother, 700, status='Calved')
        self.insemination(self.mother, 30)
        self.assertEqual(self.outcome(old, 'Pregnant').status_code, 409)
        self.assertEqual(self.outcome(old, 'Failed').status_code, 200)
        self.assertEqual(self.get(f'/api/animals/{self.mother.id}')['breeding_status'], 'Bred - Pending')
