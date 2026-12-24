"""Add Cow saves her sire and whether she has calved; every endpoint gives the same last calving date."""
from __future__ import annotations

from datetime import timedelta

from flask import render_template

from app import db
from app.models.livestock import Cow
from app.services.export_service import AnimalPassportService
from tests.test_milking_and_breeding_status import StatusTestCase


class AddCowTestCase(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.born = self.today - timedelta(days=1500)
        self.calved = (self.today - timedelta(days=40)).isoformat()

    def add(self, **body):
        return self.client.post('/api/herd', headers=self.headers, json={
            'tag_number': 'NEW-1', 'date_of_birth': self.born.isoformat(), **body})

    def added(self, **body):
        response = self.add(**body)
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def assert_refused(self, field, reason, **body):
        response = self.add(**body)
        self.assertEqual(response.status_code, 400, response.get_json())
        self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')
        self.assertEqual(response.get_json()['fields'], {field: reason})
        self.assertEqual(Cow.query.filter_by(tenant_id=self.tenant_id).count(), 0)

    def bodies(self, cow_id):
        """The animal as every animal endpoint returns it."""
        return {
            'record': self.get(f'/api/animals/{cow_id}'),
            'herd record': self.get(f'/api/herd/{cow_id}'),
            'herd list': next(row for row in self.get('/api/herd')['items'] if row['id'] == cow_id),
            'cows': next(row for row in self.get('/api/herd/cows') if row['id'] == cow_id),
            'milk history': self.get(f'/api/animals/{cow_id}/milk-history')['animal'],
            'update': self.client.patch(f'/api/animals/{cow_id}', json={}, headers=self.headers).get_json(),
        }


class SavedFieldsTests(AddCowTestCase):
    def test_sire_and_calving_are_saved_and_returned_by_every_endpoint(self):
        body = self.added(sire_name=' Maplewood ', has_calved=True, last_calving_date=self.calved,
                          milking_status='Lactating')
        for where, seen in {'answer': body, **self.bodies(body['id'])}.items():
            with self.subTest(where):
                self.assertEqual((seen['sire_name'], seen['has_calved'], seen['last_calving_date']),
                                 ('Maplewood', True, self.calved))
        self.assertEqual(body['days_in_milk'], 40)

    def test_nothing_sent_means_unknown(self):
        body = self.added()
        self.assertEqual((body['sire_name'], body['has_calved'], body['last_calving_date']), (None, None, None))
        self.assertEqual(body['milking_status'], 'Heifer')

    def test_has_calved_false_is_kept(self):
        self.assertIs(self.added(has_calved=False, milking_status='Heifer')['has_calved'], False)

    def test_has_calved_without_a_milking_status_is_unknown_never_heifer(self):
        body = self.added(has_calved=True)
        for where, seen in {'answer': body, **self.bodies(body['id'])}.items():
            with self.subTest(where):
                self.assertIsNone(seen['milking_status'])
                self.assertNotIn('Heifer', (seen['current_status'], seen.get('status')))
        self.assertEqual(self.get('/api/herd?milking_status=Heifer')['items'], [])

    def test_a_cow_in_milk_or_dry_has_calved(self):
        self.assertIs(self.added(milking_status='Lactating')['has_calved'], True)
        self.assertIs(self.added(tag_number='NEW-2', milking_status='Dry')['has_calved'], True)

    def test_a_cow_known_to_have_calved_cannot_become_a_heifer_later(self):
        cow = db.session.get(Cow, self.added(has_calved=True)['id'])
        response = self.patch_cow(cow, milking_status='Heifer')
        self.assertEqual(response.get_json()['fields'], {'milking_status': 'has_calved'})


class RefusedTests(AddCowTestCase):
    def test_calf_or_heifer_that_has_calved(self):
        for field in ('milking_status', 'current_status'):
            for status in ('Calf', 'Heifer'):
                with self.subTest(field=field, status=status):
                    self.assert_refused('milking_status', 'has_calved', has_calved=True, **{field: status})

    def test_in_milk_or_dry_but_not_calved(self):
        for field in ('milking_status', 'current_status'):
            for status in ('Lactating', 'Dry'):
                with self.subTest(field=field, status=status):
                    self.assert_refused('has_calved', 'contradicts_milking_status', has_calved=False,
                                        **{field: status})

    def test_has_calved_must_be_true_or_false(self):
        for value in ('yes', 'true', 1):
            with self.subTest(value=value):
                self.assert_refused('has_calved', 'invalid', has_calved=value)

    def test_last_calving_date_only_for_a_cow_that_has_calved(self):
        for stated in ({}, {'has_calved': False}, {'milking_status': 'Lactating'}):
            with self.subTest(stated=stated):
                self.assert_refused('last_calving_date', 'has_calved_required',
                                    last_calving_date=self.calved, **stated)

    def test_impossible_last_calving_dates(self):
        for day, reason in (('11/09/2026', 'invalid'),
                            ((self.today + timedelta(days=1)).isoformat(), 'in_future'),
                            ((self.born - timedelta(days=1)).isoformat(), 'before_birth')):
            with self.subTest(reason):
                self.assert_refused('last_calving_date', reason, has_calved=True, last_calving_date=day)

    def test_a_dry_date_before_the_calving_given(self):
        day = (self.today - timedelta(days=50)).isoformat()
        self.assert_refused('dry_date', 'before_calving', has_calved=True, last_calving_date=self.calved,
                            milking_status='Dry', dry_date=day)


class LastCalvedTests(AddCowTestCase):
    def test_the_herd_list_and_her_own_record_give_the_same_date(self):
        cow = self.cow(status='Heifer')
        answer = self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                                  json={'calving_date': self.calved, 'delivery_outcome': 'Live Birth'})
        self.assertEqual(answer.status_code, 201, answer.get_json())
        for where, seen in {'calving answer': answer.get_json()['mother'], **self.bodies(cow.id)}.items():
            with self.subTest(where):
                self.assertEqual(seen['last_calving_date'], self.calved)
                self.assertEqual(seen['lastCalved'], self.calved)  # deprecated copy
        self.assertEqual(self.get('/api/herd')['summary']['latest_calved'], self.calved)

    def test_a_corrected_date_is_the_one_everything_uses(self):
        cow = self.cow(status='Heifer')
        self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                         json={'calving_date': self.calved, 'delivery_outcome': 'Live Birth'})
        corrected = (self.today - timedelta(days=45)).isoformat()
        self.patch_cow(cow, last_calving_date=corrected)
        row = self.get('/api/herd')['items'][0]
        self.assertEqual((row['last_calving_date'], row['days_in_milk'], row['days_open']), (corrected, 45, 45))
        self.assertEqual(self.get('/api/herd')['summary']['latest_calved'], corrected)

    def test_an_animal_that_never_calved_has_none(self):
        cow = self.cow(status='Heifer')
        row = self.get('/api/herd')['items'][0]
        self.assertEqual((row['id'], row['last_calving_date'], row['lastCalved']), (cow.id, None, None))


class NameAndBreedTests(AddCowTestCase):
    """Nobody said: null, never a word the farmer did not choose."""

    def name_and_breed(self, cow_id):
        bodies = self.bodies(cow_id)
        bodies.pop('cows')  # GET /api/herd/cows has no breed.
        return {where: (seen['name'], seen['breed'], seen['breed_status']) for where, seen in bodies.items()}

    def assert_name_and_breed(self, cow_id, name, breed):
        for where, seen in self.name_and_breed(cow_id).items():
            with self.subTest(where):
                self.assertEqual(seen, (name, breed, breed))
        db.session.expire_all()
        cow = db.session.get(Cow, cow_id)
        self.assertEqual((cow.name, cow.breed_status), (name, breed))

    def test_a_cow_added_without_them_has_neither(self):
        for n, sent in enumerate(({}, {'name': None, 'breed_status': None}, {'name': '', 'breed_status': ''},
                                  {'name': '  ', 'breed': '  '})):
            with self.subTest(sent=sent):
                body = self.added(tag_number=f'NEW-{n}', **sent)
                self.assertEqual((body['name'], body['breed'], body['breed_status']), (None, None, None))
                self.assert_name_and_breed(body['id'], None, None)

    def test_what_is_given_is_saved(self):
        for n, field in enumerate(('breed_status', 'breed')):
            with self.subTest(field):
                body = self.added(tag_number=f'NEW-{n}', name=' Malaika ', **{field: ' Ayrshire '})
                self.assertEqual((body['name'], body['breed'], body['breed_status']), ('Malaika', 'Ayrshire', 'Ayrshire'))
                self.assert_name_and_breed(body['id'], 'Malaika', 'Ayrshire')

    def test_an_edit_clears_them(self):
        for value in (None, '', '  '):
            for field in ('breed_status', 'breed'):
                with self.subTest(value=value, field=field):
                    cow = self.cow(f'CLEAR-{value!r}-{field}', breed_status='Ayrshire')
                    response = self.patch_cow(cow, name=value, **{field: value})
                    self.assertEqual(response.status_code, 200, response.get_json())
                    self.assertEqual((response.get_json()['name'], response.get_json()['breed']), (None, None))
                    self.assert_name_and_breed(cow.id, None, None)

    def test_an_edit_of_something_else_keeps_them(self):
        cow = self.cow('KEEP', breed_status='Foundation')
        self.patch_cow(cow, sire_name='Maplewood')
        self.assert_name_and_breed(cow.id, 'KEEP', 'Foundation')

    def test_her_passport_does_not_print_none(self):
        context = AnimalPassportService.build_passport_context(animal_id=self.added()['id'], tenant_id=self.tenant_id)
        with self.app.test_request_context():
            self.assertNotIn('>None<', render_template('pdf/animal_passport.html', **context))


class DatabaseRefusalTests(AddCowTestCase):
    """Only the rule on tag numbers may answer that the tag is taken."""

    def test_a_tag_taken_by_another_cow(self):
        self.cow('TAKEN')
        cow = self.cow('MINE')
        archived = self.cow('TAKEN', is_active=False)
        answers = [self.add(tag_number='TAKEN'), self.patch_cow(cow, tag_number='TAKEN'),
                   self.patch_cow(archived, is_active=True)]  # the last one reaches the database's own rule
        for answer in answers:
            self.assertEqual((answer.status_code, answer.get_json()['code']), (409, 'CONFLICT'))
            self.assertIn('tag_number already exists', answer.get_json()['error'])

    def test_a_dam_that_does_not_exist(self):
        cow = self.cow()
        for answer in (self.add(dam_id=999999), self.patch_cow(cow, dam_id=999999)):
            self.assertEqual((answer.status_code, answer.get_json()['code'], answer.get_json().get('fields')),
                             (400, 'VALIDATION_ERROR', {'dam_id': 'not_found'}))
