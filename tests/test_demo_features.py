"""The demo farm shows each feature with records made by the app's own services, dated from the seed day."""
from datetime import date, datetime, timedelta
from unittest import mock

import time_machine
from sqlalchemy import text

from app import db
from app.models.livestock import BreedingLog, Cow
from app.models.notification import Notification
from app.models.supply import MilkLog
from app.services.calving_service import CalvingService
from app.services.calving_undo_service import CalvingUndoService
from app.services.demo_account import DemoAccount
from app.services.demo_seed_service import DemoSeedService
from app.services.milking_status_service import MilkingStatusService
from app.services.status_repair_service import StatusRepairService
from app.utils.clock import farm_timezone, farm_today, to_farm_date, utc_now
from tests.factories import make_cow
from tests.test_demo_account import DemoTestCase

MILK_DAYS = 14


class DemoFeatureTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.demo_headers()
        self.animals = self.get('herd?per_page=100')['items']

    def get(self, path):
        response = self.client.get(f'/api/{path}', headers=self.headers)
        self.assertEqual(response.status_code, 200, (path, response.get_json()))
        return response.get_json()

    def having(self, **wanted):
        return [a for a in self.animals if all(a[key] == value for key, value in wanted.items())]

    def milking_list(self):
        return {a['id'] for a in self.get('herd?milking_status=Lactating&per_page=100')['items']}

    def calvings(self):
        for animal in self.animals:
            for event in self.get(f"animals/{animal['id']}/events?category=Breeding&per_page=100")['items']:
                if event['calving_details']:
                    yield animal, event['calving_details']

    # -- statuses ----------------------------------------------------------------------------

    def test_every_animal_has_both_statuses_and_none_is_milking_pregnant(self):
        self.assertTrue(self.animals)
        for animal in self.animals:
            self.assertIn(animal['milking_status'], MilkingStatusService.VALUES, animal['name'])
            self.assertIn(animal['breeding_status'], ('Open', 'Bred - Pending', 'Pregnant', 'Not Applicable'))
        self.assertEqual(Cow.query.filter_by(tenant_id=self.demo_tenant.id, status='Pregnant').count(), 0)

    def test_the_status_repair_finds_nothing_to_correct(self):
        self.assertEqual(StatusRepairService.findings(tenant_id=self.demo_tenant.id), [])

    # -- one real record of each feature -------------------------------------------------------

    def test_a_lactating_and_pregnant_cow_is_on_the_milking_list(self):
        both = self.having(milking_status='Lactating', breeding_status='Pregnant')
        self.assertTrue(both)
        self.assertLessEqual({a['id'] for a in both}, self.milking_list())

    def test_one_cow_is_due_to_dry_within_a_week_and_one_is_overdue(self):
        board = self.get('herd/drying')
        days_left = {row['drying']['state']: row['drying']['days_left'] for row in board['items']}
        self.assertTrue(0 < days_left['upcoming'] <= 7, days_left)
        self.assertLess(days_left['overdue'], 0)
        self.assertEqual((board['counts']['upcoming'], board['counts']['overdue']), (1, 1))

    def test_a_dry_cow_has_the_day_she_was_dried_and_its_event(self):
        dry = self.having(milking_status='Dry')
        self.assertTrue(dry)
        for cow in dry:
            events = self.get(f"animals/{cow['id']}/events?category=Breeding&per_page=100")['items']
            dried = [e['drying_details']['dry_date'] for e in events if e['drying_details']]
            self.assertIn(cow['dry_date'], dried, cow['name'])

    def test_a_pregnant_heifer_is_not_on_the_milking_list(self):
        heifers = self.having(milking_status='Heifer', breeding_status='Pregnant')
        self.assertTrue(heifers)
        self.assertFalse({a['id'] for a in heifers} & self.milking_list())

    def test_a_pregnancy_check_is_due_and_its_result_can_be_recorded(self):
        due = [row for row in self.get('breeding?per_page=100')['items'] if row['pregnancy_check_due']]
        self.assertTrue(due)
        self.assertTrue(all(row['can_record_result'] for row in due))

    def test_buyers_have_usual_litres_and_some_already_have_todays_milk(self):
        self.assert_a_buyer_is_left_to_serve_with_milk_for_it()

    def test_a_buyer_is_left_to_serve_on_every_day_of_the_week(self):
        noon = datetime.combine(farm_today(), datetime.min.time(), farm_timezone()) + timedelta(hours=12)
        for ahead in range(1, 8):
            moment = noon + timedelta(days=ahead)
            with self.subTest(f'{moment:%A}'), time_machine.travel(moment, tick=False):
                DemoSeedService.seed()
                self.headers = self.demo_headers()
                self.assert_a_buyer_is_left_to_serve_with_milk_for_it()

    def assert_a_buyer_is_left_to_serve_with_milk_for_it(self):
        form = self.get(f'finance/deliveries/batch?date={farm_today().isoformat()}')
        self.assertTrue(all(buyer['usual_liters'] for buyer in form['buyers']), form)
        served = [buyer for buyer in form['buyers'] if buyer['already_delivered']]
        waiting = [buyer for buyer in form['buyers'] if not buyer['already_delivered']]
        self.assertTrue(served)
        self.assertTrue(waiting, 'one is left to deliver to')
        left = form['available_liters'] - form['delivered_liters']
        self.assertGreaterEqual(left, sum(buyer['usual_liters'] for buyer in waiting))

    def test_a_health_record_waits_for_a_follow_up_without_invented_details(self):
        waiting = self.get('clinical/vet-visits/follow-ups/pending')
        self.assertEqual(len(waiting), 1)
        self.assertTrue(0 < (date.fromisoformat(waiting[0]['follow_up_date']) - farm_today()).days <= 7, waiting)
        self.assertEqual((waiting[0]['vet_name'], waiting[0]['severity']), (None, None))

    def test_one_calving_can_be_undone_and_one_cannot_because_the_calf_has_records(self):
        calvings = list(self.calvings())
        blocked = [c for _, c in calvings if 'calf_has_records' in c['blocked_by']]
        self.assertTrue(blocked)
        self.assertFalse(any(c['needs_milking_status'] for _, c in calvings))
        free = [(cow, c) for cow, c in calvings if not c['blocked_by']]
        self.assertEqual(len(free), 1, free)
        # can_undo answers for the signed-in person, and a demo visitor may change nothing.
        self.assertFalse(any(c['can_undo'] for _, c in calvings))

        cow, calving = free[0]
        self.assertEqual(len(calving['calves']), 1)
        CalvingUndoService.undo(self.demo_tenant.id, cow['id'], calving['calving_id'], {'reason': 'Wrong cow'},
                                DemoAccount.owner().id)
        mother = self.get(f"herd/{cow['id']}")
        self.assertEqual((mother['milking_status'], mother['breeding_status']), ('Dry', 'Pregnant'))

    # -- milk --------------------------------------------------------------------------------

    def test_milking_cows_have_milk_for_the_last_fourteen_days(self):
        today = farm_today()
        for animal in self.having(milking_status='Lactating'):
            recorded = {to_farm_date(log.timestamp) for log in MilkLog.query.filter_by(cow_id=animal['id'])}
            # A cow's first four days give colostrum to her calf; before that she was dry.
            since = max(today - timedelta(days=MILK_DAYS), date.fromisoformat(animal['last_calving_date']) + timedelta(days=4))
            wanted = {since + timedelta(days=n) for n in range((today - since).days)}
            self.assertLessEqual(wanted, recorded, animal['name'])
            if wanted:
                self.assertIsNotNone(animal['milk_per_day_liters'], animal['name'])
        self.assertEqual(self.get('herd/drying')['counts']['missing_records'], 0)

    def test_no_milk_is_recorded_for_a_dry_day_or_twice_for_a_session(self):
        cows = {cow.id: cow for cow in Cow.query.filter_by(tenant_id=self.demo_tenant.id)}
        seen = set()
        for log in MilkLog.query.filter_by(tenant_id=self.demo_tenant.id):
            day = to_farm_date(log.timestamp)
            self.assertNotIn((log.cow_id, day, log.session), seen)
            seen.add((log.cow_id, day, log.session))
        for cow_id, day in {(cow_id, day) for cow_id, day, _ in seen}:
            self.assertFalse(MilkingStatusService.was_dry_on(cows[cow_id], day), (cows[cow_id].name, day))


class DemoSeedSafetyTests(DemoTestCase):
    def _relative(self, today):
        """Every date of the herd as days from ``today``."""
        tenant_id = DemoAccount.tenant().id
        days = lambda value: None if value is None else (value - today).days  # noqa: E731
        cows = {cow.id: cow for cow in Cow.query.filter_by(tenant_id=tenant_id)}
        return {
            'cows': {cow.tag_number: (cow.status, cow.pregnancy_status, days(cow.date_of_birth),
                                      days(MilkingStatusService.last_calving_date(cow)), days(cow.due_date),
                                      days(MilkingStatusService.dry_date(cow))) for cow in cows.values()},
            'inseminations': sorted((cows[log.cow_id].tag_number, days(log.insemination_date), log.status)
                                    for log in BreedingLog.query.filter_by(tenant_id=tenant_id)),
            'milk': sorted({(cows[log.cow_id].tag_number, days(to_farm_date(log.timestamp)))
                            for log in MilkLog.query.filter_by(tenant_id=tenant_id)}),
        }

    def test_two_different_days_give_the_same_farm_relative_to_each_day(self):
        found = []
        for moment in (datetime(2027, 2, 27, 0, 5), datetime(2027, 3, 11, 0, 5)):
            with time_machine.travel(moment.replace(tzinfo=farm_timezone()), tick=False):
                DemoSeedService.seed()
                found.append(self._relative(moment.date()))
                self.assertEqual(StatusRepairService.findings(tenant_id=DemoAccount.tenant().id), [])
        self.assertEqual(found[0], found[1])

    def _other_farms_rows(self):
        rows = {}
        for table in db.metadata.sorted_tables:
            if 'tenant_id' in table.c:
                rows[table.name] = db.session.execute(
                    table.select().where(table.c.tenant_id != self.demo_tenant.id).order_by(*table.primary_key)).all()
        return rows

    def test_no_other_farms_rows_change(self):
        self.create_user(username='neighbour', password='password', role='FARMER')
        # The same tags as the demo's: the seed must find its own cows only.
        for tag in ('SF-001', 'SF-017'):
            make_cow(tenant=self.tenant, tag_number=tag)
        db.session.commit()
        before = self._other_farms_rows()

        DemoSeedService.seed()

        db.session.expire_all()
        self.assertEqual(self._other_farms_rows(), before)

    def test_a_seed_that_fails_halfway_leaves_the_previous_farm(self):
        ids = {cow.id for cow in Cow.query.filter_by(tenant_id=self.demo_tenant.id)}
        tenant_id = self.demo_tenant.id

        with mock.patch.object(CalvingService, 'record_calving', return_value=({'error': 'no'}, 500)):
            with self.assertRaises(RuntimeError):
                DemoSeedService.seed()

        self.assertEqual({cow.id for cow in Cow.query.filter_by(tenant_id=tenant_id)}, ids)

    def test_the_seed_queues_no_reminder_and_writes_no_notification(self):
        with mock.patch('app.tasks.breeding_tasks.send_breeding_reminder.apply_async') as queued:
            DemoSeedService.seed()
        queued.assert_not_called()
        self.assertEqual(Notification.query.filter_by(tenant_id=DemoAccount.tenant().id).count(), 0)

    def test_the_session_works_normally_after_a_seed(self):
        session = db.session()
        DemoSeedService.seed()
        self.assertIs(db.session(), session)
        db.session.execute(text('SELECT 1'))
        self.assertLessEqual(DemoAccount.tenant().created_at, utc_now())
