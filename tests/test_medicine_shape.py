"""Medicine has one shape in every health answer: ``medications``, a list of texts (BR-062)."""
from __future__ import annotations

from app import db
from app.models.livestock import AnimalTimelineEvent, MedicalRecord, VetVisit
from app.models.user import Role
from app.utils.clock import utc_now
from tests.test_recorded_or_null import HealthRecordTestCase

WITH_DOSE = {'name': 'Oral rehydration salts', 'dose': '2 L twice daily'}
AS_TEXT = 'Oral rehydration salts (2 L twice daily)'


class MedicineShapeTests(HealthRecordTestCase):
    def event_medicine(self):
        items = self.client.get(f'/api/animals/{self.cow.id}/events', headers=self.headers).get_json()['items']
        return [item['event_data'] for item in items if item['event_type'] == 'medical']

    def test_whatever_shape_is_sent_a_list_of_texts_is_saved_and_returned(self):
        for sent, expected in (
            (['Penicillin, 10 ml', ' Bimectin ', ''], ['Penicillin, 10 ml', 'Bimectin']),
            ('Penicillin, Bimectin', ['Penicillin', 'Bimectin']),
            ([WITH_DOSE, {'name': 'Iodine'}], [AS_TEXT, 'Iodine']),
            ([], []), (None, []),
        ):
            with self.subTest(sent=sent):
                visit = self.recorded(medications=sent)
                self.assertEqual(visit['medications'], expected)
                self.assertEqual(self.listed(visit['id'])['medications'], expected)
                self.assertEqual(db.session.get(VetVisit, visit['id']).medications, expected or None)
                self.assertEqual(self.edit(visit['id'], medications=sent).get_json()['visit']['medications'], expected)
                self.assertEqual(self.event_medicine()[0]['medications'], expected)

    def test_medicine_that_is_not_text_is_refused(self):
        visit = self.recorded(medications=['Iodine'])
        for sent in (5, [5], [['Iodine']], [{'dose': '2 L'}], {'name': 'Iodine'}):
            with self.subTest(sent=sent):
                for response in (self.record(medications=sent), self.edit(visit['id'], medications=sent)):
                    self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'medications': 'invalid'}))
        self.assertEqual(self.listed(visit['id'])['medications'], ['Iodine'])

    def test_records_and_events_saved_in_the_older_shapes_are_returned_in_this_one(self):
        visit = self.recorded()
        db.session.get(VetVisit, visit['id']).medications = [WITH_DOSE]
        AnimalTimelineEvent.query.delete()
        for data in ({'medications': [WITH_DOSE]}, {'medications': None}, {'medication': 'Albendazole 10%'}):
            db.session.add(AnimalTimelineEvent(tenant_id=self.tenant_id, cow_id=self.cow.id, event_type='medical', title='Old',
                                               event_date=utc_now(), event_data=data))
        db.session.commit()
        self.assertEqual(self.listed(visit['id'])['medications'], [AS_TEXT])
        self.assertCountEqual(self.event_medicine(),
                              [{'medications': [AS_TEXT]}, {'medications': []}, {'medications': ['Albendazole 10%']}])

    def test_a_clinical_visit_and_the_milk_safety_board(self):
        vet = self.get_auth_headers(role=Role.VET)
        url = f'/api/clinical/cows/{self.cow.id}/medical'
        for medicine, expected in (('Penicillin, 10 ml', ['Penicillin, 10 ml']), (None, [])):
            with self.subTest(medicine=medicine):
                body = {'diagnosis': 'Mastitis', 'medication': medicine, 'withdrawal_days': 3}
                record = self.client.post(url, json=body, headers=vet).get_json()['record']
                self.assertEqual(record['medications'], expected)
                self.assertNotIn('medication', record)
                self.assertEqual(self.event_medicine()[0]['medications'], expected)
                self.cow.is_hardlocked = True
                MedicalRecord.query.filter(MedicalRecord.id != record['id']).delete()
                db.session.commit()
                for board in ('/api/safety/dashboard', '/api/veterinary/hardlocks/active'):
                    row = self.client.get(board, headers=self.headers).get_json()['items'][0]
                    self.assertEqual((row['medications'], row['medication']), (expected, medicine))
