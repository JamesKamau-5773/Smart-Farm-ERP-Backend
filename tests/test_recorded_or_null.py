"""What nobody recorded is returned as null, never as 0 or an invented value: vet names, milk figures, calvings."""
from app import db
from app.models.livestock import AnimalTimelineEvent, VetVisit
from tests.drying_base import DryingTestCase
from tests.factories import make_tenant


class HealthRecordTestCase(DryingTestCase):
    def setUp(self):
        super().setUp()
        self.cow = self.milking('C1')
        db.session.commit()

    def record(self, **body):
        return self.client.post('/api/clinical/vet-visits', headers=self.headers, json={
            'cow_id': self.cow.id, 'visit_date': self.today.isoformat(), 'reason_for_visit': 'Checkup',
            'follow_up_status': 'Not Required', **body})

    def recorded(self, **body):
        response = self.record(**body)
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['visit']

    def saved_before(self, **fields):
        """A record from before the treatment status was required: it has none."""
        visit = VetVisit(tenant_id=self.tenant.id, animal_id=self.cow.id, vet_id=self.owner.id, visit_date=self.today,
                         reason_for_visit='Checkup', **fields)
        db.session.add(visit)
        db.session.commit()
        return visit.id

    def edit(self, visit_id, **body):
        return self.client.patch(f'/api/medical/records/{visit_id}', headers=self.headers, json=body)

    def listed(self, visit_id):
        records = self.client.get('/api/medical/records', headers=self.headers).get_json()
        return next(record for record in records if record['id'] == visit_id)


class SeverityTests(HealthRecordTestCase):
    def test_it_is_null_when_nobody_chose_one(self):
        for body in ({}, {'severity': None}, {'severity': ' '}):
            with self.subTest(body=body):
                visit = self.recorded(**body)
                self.assertIsNone(visit['severity'])
                self.assertIsNone(self.listed(visit['id'])['severity'])

    def test_a_chosen_one_is_kept_until_it_is_changed(self):
        visit_id = self.recorded(severity='High')['id']
        for body, saved in (({'diagnosis': 'Well'}, 'High'), ({'severity': 'low'}, 'Low'), ({'severity': None}, None)):
            response = self.edit(visit_id, **body)
            self.assertEqual((response.status_code, response.get_json()['visit']['severity']), (200, saved))

    def test_an_unknown_one_is_refused(self):
        visit_id = self.recorded(severity='High')['id']
        for response in (self.record(severity='Severe'), self.edit(visit_id, severity='Severe')):
            self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'severity': 'invalid'}))


class TreatmentStatusTests(HealthRecordTestCase):
    def test_a_new_record_keeps_the_status_it_was_saved_with(self):
        date = self.day(7).isoformat()
        for status, follow_up_date in (('Completed', None), ('Completed', date), ('Scheduled', date),
                                       ('Not Required', None), ('Not Required', date)):
            with self.subTest(status=status, follow_up_date=follow_up_date):
                visit = self.recorded(follow_up_status=status, follow_up_date=follow_up_date)
                self.assertEqual(visit['follow_up_status'], status)
                listed = self.listed(visit['id'])
                self.assertEqual((listed['follow_up_status'], listed['follow_up_date']), (status, follow_up_date))
                self.assertEqual(listed['follow_up_completed_at'] is not None, status == 'Completed')
                self.assertEqual(listed['follow_up_required'], status != 'Completed' and follow_up_date is not None)

    def test_an_edit_keeps_the_status(self):
        visit_id = self.recorded()['id']
        date = self.day(7).isoformat()
        for body, saved in (({'follow_up_status': 'Scheduled', 'follow_up_date': date}, 'Scheduled'),
                            ({'follow_up_status': 'Completed', 'follow_up_date': date}, 'Completed'),
                            ({'diagnosis': 'Well'}, 'Completed')):
            self.assertEqual(self.edit(visit_id, **body).status_code, 200)
            self.assertEqual(self.listed(visit_id)['follow_up_status'], saved)

    def test_an_unknown_one_is_refused(self):
        visit_id = self.recorded()['id']
        for response in (self.record(follow_up_status='Nonsense'), self.edit(visit_id, follow_up_status='Nonsense')):
            self.assertEqual((response.status_code, response.get_json()['fields']),
                             (400, {'follow_up_status': 'invalid'}))


class VetNameTests(HealthRecordTestCase):
    def test_it_is_optional_and_null_when_not_given(self):
        for body, saved in (({}, None), ({'vet_name': '  '}, None), ({'vet_name': None}, None),
                            ({'vet_name': ' Dr. Wairimu '}, 'Dr. Wairimu')):
            with self.subTest(body=body):
                response = self.record(**body)
                self.assertEqual(response.status_code, 201, response.get_json())
                visit = response.get_json()['visit']
                self.assertEqual(visit['vet_name'], saved)
                self.assertEqual(db.session.get(VetVisit, visit['id']).vet_name, saved)

    def test_it_can_be_corrected_and_cleared_and_is_left_alone_when_not_sent(self):
        visit_id = self.record(vet_name='Dr. Wairimu').get_json()['visit']['id']
        for body, saved in (({'diagnosis': 'Well'}, 'Dr. Wairimu'), ({'vet_name': 'Dr. Otieno'}, 'Dr. Otieno'),
                            ({'vet_name': ''}, None)):
            response = self.client.patch(f'/api/medical/records/{visit_id}', headers=self.headers, json=body)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(db.session.get(VetVisit, visit_id).vet_name, saved)

    def test_a_name_that_cannot_be_saved_is_refused(self):
        for name, why in (('x' * 121, 'too_long'), (7, 'invalid')):
            response = self.record(vet_name=name)
            self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'vet_name': why}))


class MilkFigureTests(DryingTestCase):
    def figures(self, cow):
        animal = self.client.get(f'/api/animals/{cow.id}', headers=self.headers).get_json()
        history = self.client.get(f'/api/animals/{cow.id}/milk-history', headers=self.headers).get_json()
        economics = self.client.get(f'/api/reports/animal-economics/{cow.id}', headers=self.headers).get_json()
        return animal, history, economics

    def test_a_cow_with_no_milk_recorded_has_null_figures(self):
        cow = self.milking('C1')
        db.session.commit()
        animal, history, economics = self.figures(cow)
        self.assertEqual((animal['yesterday_yield_liters'], animal['seven_day_average_liters']), (None, None))
        for key in ('total_logged', 'average_yield', 'peak_yield', 'total', 'average', 'peak'):
            self.assertIsNone(history['summary'][key], key)
        self.assertEqual(history['summary']['session_count'], 0)
        self.assertIsNone(economics['lifetime_milk_contribution']['saleable_milk_liters'])

    def test_yesterday_is_null_when_only_other_days_were_recorded(self):
        cow = self.milking('C1')
        self.milk(cow, 7, 3)
        db.session.commit()
        animal, history, economics = self.figures(cow)
        self.assertEqual((animal['yesterday_yield_liters'], animal['seven_day_average_liters']), (None, 7.0))
        self.assertEqual((history['summary']['total_logged'], history['summary']['peak_yield']), (7.0, 7.0))
        self.assertEqual(economics['lifetime_milk_contribution']['saleable_milk_liters'], 7.0)

    def test_a_recorded_zero_stays_zero(self):
        cow = self.milking('C1')
        self.milk(cow, 0, 1)
        db.session.commit()
        animal, history, economics = self.figures(cow)
        self.assertEqual((animal['yesterday_yield_liters'], animal['seven_day_average_liters']), (0.0, 0.0))
        self.assertEqual((history['summary']['total_logged'], history['summary']['average_yield']), (0.0, 0.0))
        self.assertEqual(economics['lifetime_milk_contribution']['saleable_milk_liters'], 0.0)


    def test_the_average_divides_by_the_days_that_have_records(self):
        three, none = self.milking('THREE'), self.milking('NONE')
        self.milk(three, 10, 1, 3, 7)
        self.milk(three, 2, 3, session='Evening')   # the same day: still three days
        self.milk(three, 90, 0, 8)                  # today and the day before the seven do not count
        db.session.commit()
        for cow, average, days in ((three, 10.67, 3), (none, None, 0)):
            animal = self.client.get(f'/api/animals/{cow.id}', headers=self.headers).get_json()
            self.assertEqual((animal['seven_day_average_liters'], animal['seven_day_recorded_days']), (average, days))

    def test_the_herd_list_has_each_cows_milk_per_day(self):
        self.milk(self.milking('THREE'), 10, 1, 3, 7)
        self.milk(self.milking('ZERO'), 0, 2)
        self.milking('NONE')
        other = make_tenant(name='Other farm')
        self.milk(self.milking('THEIRS', tenant=other), 30, 1)
        db.session.commit()
        items = self.client.get('/api/herd', headers=self.headers).get_json()['items']
        self.assertEqual({i['tag_number']: (i['milk_per_day_liters'], i['milk_per_day_recorded_days']) for i in items},
                         {'THREE': (10.0, 3), 'ZERO': (0.0, 1), 'NONE': (None, 0)})
        self.assertNotIn('milk', items[0])


class CalvingChoiceTests(DryingTestCase):
    def setUp(self):
        super().setUp()
        self.cow = self.pregnant('C1', 0)
        db.session.commit()

    def calve(self, **body):
        return self.client.post(f'/api/animals/{self.cow.id}/calving', headers=self.headers,
                                json={'calving_date': self.today.isoformat(), **body})

    def test_the_choices_are_returned(self):
        response = self.client.get('/api/animals/calving-options', headers=self.headers)
        self.assertEqual((response.status_code, response.get_json()), (200, {
            'calving_ease': ['Normal', 'Assisted', 'Difficult', 'Caesarean'],
            'delivery_outcome': ['Live Birth', 'Stillborn']}))

    def test_ease_not_given_is_null_and_never_written(self):
        response = self.calve(delivery_outcome='Live Birth', calf_tag='CALF', calving_ease=None)
        self.assertEqual(response.status_code, 201, response.get_json())
        event = response.get_json()['event']
        self.assertEqual((event['event_data']['calving_ease'], event['description']),
                         (None, 'Delivery outcome: Live Birth.'))
        for saved in AnimalTimelineEvent.query.filter(AnimalTimelineEvent.event_type.in_(('calving', 'birth'))):
            self.assertIsNone(saved.event_data['calving_ease'])
            self.assertNotIn('ease', saved.description)

    def test_a_given_ease_is_saved_by_its_name_in_the_list(self):
        for given, saved in (('assisted', 'Assisted'), ('Unassisted', 'Normal')):
            event = self.calve(delivery_outcome='Stillborn', calving_ease=given).get_json()['event']
            self.assertEqual((event['event_data']['calving_ease'], event['description']),
                             (saved, f'Delivery outcome: Stillborn. Calving ease: {saved}.'))

    def test_an_unknown_ease_is_refused(self):
        for given in ('None', 'Easy', 3):
            response = self.calve(delivery_outcome='Live Birth', calving_ease=given)
            self.assertEqual((response.status_code, response.get_json().get('fields')), (400, {'calving_ease': 'invalid'}))
        self.assertEqual(AnimalTimelineEvent.query.count(), 0)

    def test_a_missing_birth_outcome_is_refused_everywhere_a_calving_is_recorded(self):
        day = self.today.isoformat()
        for path, body in ((f'/api/animals/{self.cow.id}/calving', {'calving_date': day}),
                           (f'/api/animals/{self.cow.id}/calving', {'calving_date': day, 'delivery_outcome': '  '}),
                           (f'/api/animals/{self.cow.id}/events', {'event_type': 'calving', 'title': 'Calved', 'event_date': day}),
                           ('/api/v1/breeding/calving', {'cow_id': self.cow.id, 'calving_date': day})):
            with self.subTest(path=path, body=body):
                response = self.client.post(path, headers=self.headers, json=body)
                self.assertEqual((response.status_code, response.get_json().get('fields')),
                                 (400, {'delivery_outcome': 'required'}))
        self.assertEqual((self.cow.status, self.cow.pregnancy_status, AnimalTimelineEvent.query.count()),
                         ('Lactating', 'Pregnant', 0))

    def test_the_stillborn_flag_still_counts_as_an_outcome(self):
        event = self.calve(is_stillborn=False).get_json()['event']
        self.assertEqual(event['event_data']['delivery_outcome'], 'Live Birth')
