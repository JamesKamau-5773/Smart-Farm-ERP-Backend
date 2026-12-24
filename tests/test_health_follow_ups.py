"""Which health records are still waiting for a follow-up, on new, edited and older records."""
from app import db
from app.models.livestock import VetVisit
from tests.factories import make_tenant
from tests.test_recorded_or_null import HealthRecordTestCase

CLOSED = ('Completed', 'Cancelled')
UNDER_TREATMENT = 'Not Required'  # the app's name for it


class FollowUpTestCase(HealthRecordTestCase):
    def setUp(self):
        super().setUp()
        self.date = self.day(7).isoformat()

    def pending(self):
        response = self.client.get('/api/clinical/vet-visits/follow-ups/pending', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return {row['id'] for row in response.get_json()}

    def assert_pending(self, visit_id, expected):
        self.assertEqual(visit_id in self.pending(), expected)
        self.assertEqual(self.listed(visit_id)['follow_up_required'], expected)


class PendingFollowUpTests(FollowUpTestCase):
    def test_a_dated_follow_up_is_listed_whatever_the_status_until_it_is_closed(self):
        for status in (UNDER_TREATMENT, 'Pending', 'Scheduled', 'Overdue', None, *CLOSED):
            with self.subTest(status=status):
                new = (self.recorded(follow_up_status=status, follow_up_date=self.date)['id'] if status
                       else self.saved_before(follow_up_date=self.day(7), follow_up_required=True))
                self.assert_pending(new, status not in CLOSED)
                edited = self.recorded()['id']
                self.assert_pending(edited, False)
                self.edit(edited, follow_up_status=status, follow_up_date=self.date)
                self.assert_pending(edited, status not in CLOSED)

    def test_the_app_form_for_under_treatment_with_a_date(self):
        """The app sends follow_up_required false beside the status."""
        visit = self.recorded(follow_up_status=UNDER_TREATMENT, follow_up_date=self.date, follow_up_required=False)
        self.assertEqual(visit['follow_up_status'], UNDER_TREATMENT)
        self.assert_pending(visit['id'], True)

    def test_it_leaves_the_list_once_completed_or_closed(self):
        ways = (
            lambda visit_id: self.client.put(f'/api/clinical/vet-visits/{visit_id}/follow-up/complete',
                                             headers=self.headers, json={}),
            lambda visit_id: self.edit(visit_id, follow_up_status='Completed'),
            lambda visit_id: self.edit(visit_id, follow_up_status='Cancelled'),
        )
        for close in ways:
            visit_id = self.recorded(follow_up_status=UNDER_TREATMENT, follow_up_date=self.date)['id']
            self.assert_pending(visit_id, True)
            self.assertEqual(close(visit_id).status_code, 200)
            self.assert_pending(visit_id, False)

    def test_a_record_saved_before_this_rule_is_listed_and_not_changed(self):
        visit_id = self.recorded(follow_up_status=UNDER_TREATMENT, follow_up_date=self.date)['id']
        db.session.get(VetVisit, visit_id).follow_up_required = False  # as it was saved then
        db.session.commit()
        self.assertIn(visit_id, self.pending())
        self.assertIs(self.listed(visit_id)['follow_up_required'], False)

    def test_another_farms_follow_ups_are_not_listed(self):
        visit_id = self.recorded(follow_up_date=self.date)['id']
        db.session.get(VetVisit, visit_id).tenant_id = make_tenant(name='Other farm').id
        db.session.commit()
        self.assertEqual(self.pending(), set())

    def test_a_follow_up_without_a_date(self):
        asked = self.saved_before(follow_up_required=True)
        self.assert_pending(asked, True)
        self.edit(asked, diagnosis='Well', follow_up_date=None)
        self.assert_pending(asked, True)
        self.edit(asked, follow_up_required=False)
        self.assert_pending(asked, False)

    def test_removing_the_follow_up_takes_it_off_the_list(self):
        for saved, edit, status in (
                (None, {'follow_up_date': None}, None),
                (UNDER_TREATMENT, {'follow_up_date': None}, UNDER_TREATMENT),
                ('Scheduled', {'follow_up_date': None, 'follow_up_required': False}, None)):
            with self.subTest(saved=saved):
                visit_id = (self.recorded(follow_up_status=saved, follow_up_date=self.date)['id'] if saved
                            else self.saved_before(follow_up_date=self.day(7), follow_up_required=True))
                self.assertEqual(self.edit(visit_id, **edit).status_code, 200)
                self.assert_pending(visit_id, False)
                self.assertEqual(self.listed(visit_id)['follow_up_status'], status)


class NoStatusTests(FollowUpTestCase):
    def test_an_edit_without_one_keeps_what_was_saved(self):
        """The app sends null when the status was not touched: it must not reopen a closed record."""
        for saved in (None, UNDER_TREATMENT, 'Completed'):
            visit_id = self.recorded(follow_up_status=saved)['id'] if saved else self.saved_before()
            for body in ({'diagnosis': 'Well'}, {'follow_up_status': None}, {'follow_up_date': self.date},
                         {'follow_up_date': None}):
                with self.subTest(saved=saved, body=body):
                    self.assertEqual(self.edit(visit_id, **body).status_code, 200)
                    self.assertEqual(self.listed(visit_id)['follow_up_status'], saved)
