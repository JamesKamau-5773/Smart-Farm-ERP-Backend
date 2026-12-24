"""Events added to the timeline by hand (POST /api/animals/<id>/events)."""
from app.models.livestock import AnimalTimelineEvent
from tests.test_recorded_or_null import HealthRecordTestCase


class ManualEventTitleTests(HealthRecordTestCase):
    def test_a_long_title_is_saved_shortened_like_every_other_event(self):
        for title, saved in (('x' * 120, 'x' * 120), ('x' * 121, 'x' * 119 + '…')):
            with self.subTest(length=len(title)):
                response = self.client.post(f'/api/animals/{self.cow.id}/events', headers=self.headers,
                                            json={'event_type': 'general', 'title': title, 'description': title})
                self.assertEqual(response.status_code, 201, response.get_json())
                body = response.get_json()
                self.assertEqual((body['title'], body['description']), (saved, title))
                self.assertEqual(AnimalTimelineEvent.query.filter_by(id=body['id']).one().title, saved)
