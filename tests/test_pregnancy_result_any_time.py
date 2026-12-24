"""A pregnancy result is recorded on any day from the insemination to today; the check due date is only a reminder."""
from app import db
from app.models.livestock import BreedingLog
from tests.drying_base import DryingTestCase


class PregnancyResultTestCase(DryingTestCase):
    OUTCOME_ROUTES = (('patch', '/api/v1/breeding/insemination/{}/outcome'),
                      ('put', '/api/operations/breeding-logs/{}/status'))

    def inseminated(self, tag, days_ago, status='Pending'):
        cow = self.milking(tag)
        log = BreedingLog(tenant_id=self.tenant.id, cow_id=cow.id, provided_by='VET', external_sire_code='SIRE-1',
                          insemination_date=self.day(-days_ago), expected_calving_date=self.day(280 - days_ago),
                          status=status)
        db.session.add(log)
        db.session.commit()
        return cow, log

    def save(self, log, status, route=OUTCOME_ROUTES[0], **body):
        method, url = route
        return getattr(self.client, method)(url.format(log.id), headers=self.headers, json={'status': status, **body})

    def saved(self, log):
        db.session.expire_all()
        return db.session.get(BreedingLog, log.id).status

    def assert_refused(self, response, log, status='Pending'):
        self.assertEqual((response.status_code, response.get_json().get('fields')),
                         (400, {'check_date': 'before_insemination'}))
        self.assertEqual(self.saved(log), status)


class EarlyResultTests(PregnancyResultTestCase):
    def test_both_routes_save_either_result_before_the_check_is_due(self):
        for route in self.OUTCOME_ROUTES:
            for days_ago in (0, 1, 30):
                for status in ('Pregnant', 'Failed'):
                    with self.subTest(route=route, days_ago=days_ago, status=status):
                        _, log = self.inseminated(f'{route[0]}{days_ago}{status}', days_ago)
                        response = self.save(log, status, route, check_date=self.day(-days_ago).isoformat())
                        self.assertEqual(response.status_code, 200, response.get_json())
                        self.assertEqual(self.saved(log), status)

    def test_a_check_before_the_insemination_is_refused(self):
        for route in self.OUTCOME_ROUTES:
            for status in ('Pregnant', 'Failed'):
                with self.subTest(route=route, status=status):
                    _, log = self.inseminated(f'{route[0]}{status}', 10)
                    self.assert_refused(self.save(log, status, route, check_date=self.day(-11).isoformat()), log)

    def test_a_check_in_the_future_is_refused(self):
        _, log = self.inseminated('C1', 10)
        for route in self.OUTCOME_ROUTES:
            response = self.save(log, 'Pregnant', route, check_date=self.day(1).isoformat())
            self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'check_date': 'in_future'}))
        self.assertEqual(self.saved(log), 'Pending')

    def test_a_saved_check_cannot_be_moved_before_the_insemination(self):
        cow, log = self.inseminated('C1', 10)
        self.save(log, 'Pregnant')
        early = self.day(-11).isoformat()
        self.assert_refused(self.save(log, 'Pregnant', check_date=early), log, 'Pregnant')
        self.assert_refused(self.patch(cow, breeding_status='Pregnant', check_date=early), log, 'Pregnant')
        self.assert_refused(self.patch(cow, breeding_status='Open', check_date=early), log, 'Pregnant')

    def test_an_insemination_dated_ahead_has_no_result_yet(self):
        _, log = self.inseminated('C1', -1)
        self.assert_refused(self.save(log, 'Pregnant'), log)

    def test_an_early_pregnant_sets_the_drying_date_at_once(self):
        cow, log = self.inseminated('C1', 1)
        self.assertIsNone(self.drying(cow)['due_date'])
        self.assertEqual(self.save(log, 'Pregnant').status_code, 200)
        self.assertEqual(self.drying(cow)['due_date'], self.day(279 - 60).isoformat())

    def test_a_calved_insemination_cannot_be_changed(self):
        cow, log = self.inseminated('C1', 280, 'Pregnant')
        calving = self.client.post(f'/api/animals/{cow.id}/calving', headers=self.headers,
                                   json={'calving_date': self.today.isoformat(), 'delivery_outcome': 'Live Birth'})
        self.assertEqual(calving.status_code, 201, calving.get_json())
        for route in self.OUTCOME_ROUTES:
            for status in ('Pregnant', 'Failed'):
                self.assertEqual(self.save(log, status, route).status_code, 409)
        self.assertEqual(self.saved(log), 'Calved')


class PendingChecksTests(PregnancyResultTestCase):
    def test_each_pending_one_is_listed_and_says_a_result_can_be_recorded(self):
        expected = {}
        for tag, days_ago, status, recordable, due in (
                ('AHEAD', -1, 'Pending', False, False), ('TODAY', 0, 'Pending', True, False),
                ('EARLY', 1, 'Pending', True, False), ('DUE', 45, 'Pending', True, True),
                ('DONE', 50, 'Pregnant', False, False)):
            _, log = self.inseminated(tag, days_ago, status)
            expected[log.id] = (recordable, due)
        for url in ('/api/breeding', '/api/operations/breeding-logs'):
            body = self.client.get(url, headers=self.headers).get_json()
            self.assertEqual({row['id']: (row['can_record_result'], row['pregnancy_check_due']) for row in body['items']},
                             expected)
            self.assertEqual(body['summary']['pregnancy_check_due_count'], 1)

    def test_a_recorded_result_answers_that_none_is_awaited(self):
        _, log = self.inseminated('C1', 1)
        self.assertIs(self.save(log, 'Pregnant').get_json()['can_record_result'], False)
