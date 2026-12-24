"""A health record: what it must have, when its case was completed, and the figures above the list."""
from datetime import timedelta

import time_machine

from app import db
from app.models.livestock import AnimalTimelineEvent, VetVisit
from app.models.user import Role
from app.utils.clock import utc_now
from tests.factories import make_tenant
from tests.test_recorded_or_null import HealthRecordTestCase

UNDER_TREATMENT = 'Not Required'  # the app's name for it
OPTIONAL = {'diagnosis', 'reason_for_visit', 'medications', 'recommendations'}


class RequiredFieldsTests(HealthRecordTestCase):
    def post(self, **body):
        return self.client.post('/api/clinical/vet-visits', headers=self.headers, json=body)

    def required(self):
        return {'cow_id': self.cow.id, 'visit_date': self.today.isoformat(), 'follow_up_status': UNDER_TREATMENT}

    def assert_optional_are_null(self, visit_id):
        row = db.session.query(*(getattr(VetVisit, field).is_(None) for field in sorted(OPTIONAL))).filter(
            VetVisit.id == visit_id).one()
        self.assertEqual(tuple(row), (True,) * len(OPTIONAL))

    def test_the_cow_the_date_and_the_treatment_status_are_enough(self):
        for optional in ({}, dict.fromkeys(OPTIONAL), {**dict.fromkeys(OPTIONAL, ' '), 'medications': []}):
            with self.subTest(optional=optional):
                response = self.post(**self.required(), **optional)
                self.assertEqual(response.status_code, 201, response.get_json())
                visit = response.get_json()['visit']
                self.assertEqual((visit['reason_for_visit'], visit['diagnosis'], visit['recommendations'],
                                  visit['medications']), (None, None, None, []))
                self.assert_optional_are_null(visit['id'])

    def test_each_required_field_is_named_when_missing_or_empty(self):
        for field in self.required():
            for body in ({k: v for k, v in self.required().items() if k != field}, {**self.required(), field: None},
                         {**self.required(), field: ''}):
                with self.subTest(field=field, body=body):
                    response = self.post(**body)
                    self.assertEqual((response.status_code, response.get_json()['fields']), (400, {field: 'required'}))
        self.assertEqual(set(self.post().get_json()['fields']), set(self.required()))
        self.assertEqual(VetVisit.query.count(), 0)

    def test_an_edit_can_empty_the_optional_fields_and_not_the_required_ones(self):
        visit_id = self.recorded(diagnosis='Mastitis', medications=['Penicillin'], recommendations='Rest')['id']
        self.assertEqual(self.edit(visit_id, severity='Low').status_code, 200)
        self.assertEqual(self.listed(visit_id)['reason_for_visit'], 'Checkup')  # not sent: kept
        emptied = {**dict.fromkeys(OPTIONAL, ''), **dict.fromkeys(self.required())}
        self.assertEqual(self.edit(visit_id, **emptied).status_code, 200)
        self.assert_optional_are_null(visit_id)
        kept = self.listed(visit_id)
        self.assertEqual({field: kept[field] for field in self.required()}, self.required())

    def test_it_is_on_the_animals_timeline_without_signs_of_sickness(self):
        visit_id = self.post(**self.required()).get_json()['visit']['id']
        event = AnimalTimelineEvent.query.filter_by(cow_id=self.cow.id, event_type='medical').one()
        self.assertEqual((event.title, event.description, event.event_data['vet_visit_id']),
                         ('Health record', None, visit_id))

    def test_long_signs_of_sickness_are_shortened_on_the_timeline_and_kept_in_full_on_the_record(self):
        exact = 'x' * 120
        long = 'Not eating, drooling and limping on the left hind leg ' * 5
        for signs, title in ((exact, exact), (exact + 'x', 'x' * 119 + '…'), (long, long[:119].rstrip() + '…')):
            with self.subTest(length=len(signs)):
                visit = self.recorded(reason_for_visit=signs)
                self.assertEqual(visit['reason_for_visit'], signs.strip())
                events = self.client.get(f'/api/animals/{self.cow.id}/events', headers=self.headers).get_json()['items']
                shown = [e['title'] for e in events if (e.get('event_data') or {}).get('vet_visit_id') == visit['id']]
                self.assertEqual(shown, [title])

    def test_a_clinical_visit_with_a_long_diagnosis_is_on_the_timeline_too(self):
        response = self.client.post(f'/api/clinical/cows/{self.cow.id}/medical', json={'diagnosis': 'x' * 121},
                                    headers=self.get_auth_headers(role=Role.VET))
        self.assertEqual(response.status_code, 201, response.get_json())
        event = AnimalTimelineEvent.query.filter_by(cow_id=self.cow.id, event_type='medical').one()
        self.assertEqual(event.title, 'x' * 119 + '…')


class CompletionDateTests(HealthRecordTestCase):
    def completed_at(self, visit_id):
        return self.listed(visit_id)['follow_up_completed_at']

    def complete(self, visit_id):
        return self.client.put(f'/api/clinical/vet-visits/{visit_id}/follow-up/complete', headers=self.headers, json={})

    def test_reopening_clears_it_and_completing_again_sets_a_new_one(self):
        date = self.day(7).isoformat()
        reopen = (
            lambda visit_id: self.edit(visit_id, follow_up_status=UNDER_TREATMENT),
            lambda visit_id: self.edit(visit_id, follow_up_status='Scheduled', follow_up_date=date),
            lambda visit_id: self.client.put(f'/api/clinical/vet-visits/{visit_id}/follow-up/schedule',
                                             headers=self.headers, json={'follow_up_date': date}),
        )
        complete = (self.complete, lambda visit_id: self.edit(visit_id, follow_up_status='Completed'))
        for reopened in reopen:
            for completed in complete:
                visit_id = self.recorded(follow_up_status='Completed')['id']
                first = self.completed_at(visit_id)
                self.assertIsNotNone(first)
                self.assertEqual(reopened(visit_id).status_code, 200)
                self.assertIsNone(self.completed_at(visit_id))
                with time_machine.travel(utc_now() + timedelta(minutes=5)):
                    self.assertEqual(completed(visit_id).status_code, 200)
                self.assertGreater(self.completed_at(visit_id), first)

    def test_a_record_that_stays_completed_keeps_it(self):
        visit_id = self.recorded(follow_up_status='Completed')['id']
        first = self.completed_at(visit_id)
        with time_machine.travel(utc_now() + timedelta(minutes=5)):
            self.edit(visit_id, follow_up_status='Completed', diagnosis='Well')
            self.complete(visit_id)
        self.assertEqual(self.completed_at(visit_id), first)


class FigureTests(HealthRecordTestCase):
    def figures(self):
        response = self.client.get('/api/clinical/vet-visits/summary', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def pending(self):
        return self.client.get('/api/clinical/vet-visits/follow-ups/pending', headers=self.headers).get_json()

    def test_a_farm_without_records_has_zeros(self):
        self.assertEqual(self.figures(), {'open_count': 0, 'critical_count': 0, 'follow_ups_waiting_count': 0,
                                          'resolved_count': 0})

    def test_open_and_resolved_follow_the_treatment_status(self):
        for status, open_count, resolved_count in (
                (UNDER_TREATMENT, 1, 0), ('Pending', 2, 0), ('Overdue', 3, 0), ('Completed', 3, 1), ('Cancelled', 3, 1)):
            self.recorded(follow_up_status=status)
            figures = self.figures()
            self.assertEqual((figures['open_count'], figures['resolved_count']), (open_count, resolved_count), status)

    def test_an_older_record_without_a_status_is_open_only_while_a_follow_up_waits(self):
        self.saved_before()
        self.assertEqual(self.figures()['open_count'], 0)
        self.saved_before(follow_up_date=self.day(3), follow_up_required=True)
        self.assertEqual((self.figures()['open_count'], self.figures()['follow_ups_waiting_count']), (1, 1))

    def test_critical_is_an_open_case_of_high_severity(self):
        for severity in ('High', 'Medium', 'Low', None):
            self.recorded(severity=severity)
        for status in ('Completed', 'Cancelled'):
            self.recorded(severity='High', follow_up_status=status)
        self.saved_before(severity='High')  # no status and no follow-up: not open
        self.assertEqual(self.figures()['critical_count'], 1)

    def test_critical_drops_when_the_case_is_closed_and_returns_when_it_is_reopened(self):
        visit_id = self.recorded(severity='High')['id']
        for status, critical in (('Completed', 0), (UNDER_TREATMENT, 1), ('Cancelled', 0)):
            self.edit(visit_id, follow_up_status=status)
            self.assertEqual(self.figures()['critical_count'], critical, status)

    def test_follow_ups_waiting_is_the_length_of_the_pending_list(self):
        for days in (-3, 0, 7):  # past, today and future dates all wait
            self.recorded(follow_up_status='Scheduled', follow_up_date=self.day(days).isoformat())
        self.recorded(follow_up_date=self.day(30).isoformat())
        self.recorded(follow_up_status='Pending')
        self.recorded()
        closed = self.recorded(follow_up_status='Scheduled', follow_up_date=self.day(7).isoformat())['id']
        self.assertEqual((self.figures()['follow_ups_waiting_count'], len(self.pending())), (6, 6))
        self.edit(closed, follow_up_status='Completed')
        self.assertEqual((self.figures()['follow_ups_waiting_count'], len(self.pending())), (5, 5))

    def test_another_farms_records_are_not_counted(self):
        visit_id = self.recorded(severity='High', follow_up_date=self.day(1).isoformat())['id']
        db.session.get(VetVisit, visit_id).tenant_id = make_tenant(name='Other farm').id
        db.session.commit()
        self.assertEqual(set(self.figures().values()), {0})
