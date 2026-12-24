"""The status repair only proposes; it writes nothing until it is told which cows to apply."""
from __future__ import annotations

from datetime import timedelta

from app import db
from app.models.livestock import AnimalTimelineEvent, BreedingLog, Cow
from app.services.status_repair_service import StatusRepairService
from app.utils.clock import farm_timestamp_for
from tests.factories import make_milk_log
from tests.test_milking_and_breeding_status import StatusTestCase


class StatusRepairTests(StatusTestCase):
    def milk(self, cow, days_ago):
        make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=5,
                      timestamp=farm_timestamp_for(self.today - timedelta(days=days_ago)))
        db.session.commit()

    def event(self, cow, days_ago, event_type='breeding_status_update', title='Breeding status changed to Pregnant',
              data=None):
        event = AnimalTimelineEvent(
            tenant_id=self.tenant.id, cow_id=cow.id, event_type=event_type, title=title,
            event_date=farm_timestamp_for(self.today - timedelta(days=days_ago)),
            event_data=data if data is not None else {'status': 'Pregnant'})
        db.session.add(event)
        db.session.commit()
        return event

    def rows(self, cow):
        return [(row.kind, row.proposed) for row in StatusRepairService.findings(self.tenant.id) if row.cow_id == cow.id]

    def test_inseminated_after_being_marked_pregnant_is_served(self):
        """Joyce: the overdue older insemination is left for a person to decide."""
        cow = self.cow()
        old = self.insemination(cow, 320, status='Pregnant')
        self.event(cow, 56)
        self.insemination(cow, 36)
        self.milk(cow, 28)
        self.assertEqual(self.rows(cow), [
            ('inseminated_after_pregnant', {'milking_status': 'Lactating', 'breeding_status': 'Bred - Pending'}),
            ('insemination_overdue', None)])
        StatusRepairService.apply([cow.id])
        self.assertEqual(db.session.get(Cow, cow.id).status, 'Lactating')
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Bred - Pending')
        self.assertEqual(db.session.get(BreedingLog, old.id).status, 'Pregnant')
        self.assertEqual(self.rows(cow), [('insemination_overdue', None)])  # until someone decides

    def status(self, log):
        return db.session.get(BreedingLog, log.id).status

    def test_inseminated_again_before_the_due_date_makes_the_earlier_one_unsuccessful(self):
        """The later one decides her breeding status, so only the earlier insemination changes."""
        cow = self.cow()
        earlier, later = self.insemination(cow, 150, status='Pregnant'), self.insemination(cow, 60, status='Pregnant')
        self.assertEqual(self.rows(cow), [('inseminated_again_before_due', {'insemination': 'Failed'})])
        self.assertEqual(self.status(earlier), 'Pregnant')
        StatusRepairService.apply([cow.id])
        self.assertEqual((self.status(earlier), self.status(later)), ('Failed', 'Pregnant'))
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Pregnant')
        self.assertEqual(self.rows(cow), [])

    def test_a_pregnancy_nothing_else_explains_ends_with_the_earlier_insemination(self):
        cow = self.cow()
        self.insemination(cow, 150, status='Pregnant')
        self.insemination(cow, 60, status='Failed')
        self.assertEqual(self.rows(cow), [
            ('inseminated_again_before_due', {'insemination': 'Failed', 'breeding_status': 'Open'})])
        StatusRepairService.apply([cow.id])
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Open')

    def test_an_unexplained_calving_since_then_is_left_to_a_person(self):
        cow = self.cow(last_calving_date=self.today - timedelta(days=100))
        self.insemination(cow, 150, status='Pregnant')
        self.insemination(cow, 60, status='Pregnant')
        self.assertEqual(self.rows(cow), [('inseminated_again_before_due', None)])

    def test_a_calving_linked_to_an_insemination_makes_it_calved(self):
        """Princess: calved, then marked Failed. Her statuses since the calving stay."""
        cow = self.cow(last_calving_date=self.today - timedelta(days=97))
        log = self.insemination(cow, 377, status='Failed')
        later = self.insemination(cow, 30, status='Pregnant')
        self.event(cow, 97, 'calving', 'Calved - Female', {'breeding_log_id': log.id})
        self.assertEqual(self.rows(cow), [('calving_not_on_insemination', {'insemination': 'Calved'})])
        StatusRepairService.apply([cow.id])
        self.assertEqual((self.status(log), self.status(later)), ('Calved', 'Pregnant'))
        self.assertEqual(self.get(f'/api/animals/{cow.id}')['breeding_status'], 'Pregnant')
        self.assertEqual(self.rows(cow), [])

    def test_an_unlinked_calving_is_matched_by_its_date(self):
        calved = self.today - timedelta(days=97)
        for tag, inseminated, expected in (
            ('NEAR', (377,), [{'insemination': 'Calved'}]),  # on the due date
            ('FAR', (200,), []),                             # 103 days: not this insemination's calving
            ('TWO', (377, 370), [None, None]),               # fits both: a person decides
        ):
            with self.subTest(tag):
                cow = self.cow(tag, pregnancy_status='Open', last_calving_date=calved)
                for days_ago in inseminated:
                    self.insemination(cow, days_ago, status='Failed', sire=f'S-{days_ago}')
                self.assertEqual([proposed for _, proposed in self.rows(cow)], expected)

    def test_a_calving_already_on_its_insemination_is_fine(self):
        cow = self.cow(pregnancy_status='Open', last_calving_date=self.today - timedelta(days=97))
        self.insemination(cow, 398, status='Failed')
        self.insemination(cow, 377, status='Calved')
        self.assertEqual(self.rows(cow), [])

    def test_pregnant_heifer_gets_her_pending_insemination_confirmed(self):
        cow = self.cow(status='Heifer')
        log = self.insemination(cow, 77)
        self.event(cow, 21)
        self.assertEqual(self.rows(cow), [
            ('insemination_still_pending', {'milking_status': 'Heifer', 'breeding_status': 'Pregnant',
                                            'insemination': 'Pregnant'})])
        StatusRepairService.apply([cow.id])
        self.assertEqual(db.session.get(BreedingLog, log.id).status, 'Pregnant')
        self.assertEqual(self.get('/api/herd?milking_status=Lactating')['items'], [])

    def test_saved_pregnant_milking_status_is_proposed_from_her_milk(self):
        for tag, milk_days_ago, proposed in (('A', 10, 'Lactating'), ('B', None, 'Heifer'), ('C', 85, None)):
            cow = self.cow(tag, status='Pregnant', date_of_birth=self.today - timedelta(days=800))
            if milk_days_ago is not None:
                self.milk(cow, milk_days_ago)
            expected = proposed and {'milking_status': proposed, 'breeding_status': 'Pregnant'}
            self.assertEqual(self.rows(cow), [('pregnant_saved_as_milking_status', expected)])

    def test_heifer_with_milk_records(self):
        cow = self.cow(status='Heifer', pregnancy_status='Open')
        self.milk(cow, 3)
        self.assertEqual(self.rows(cow), [
            ('heifer_with_milk', {'milking_status': 'Lactating', 'breeding_status': 'Open'})])

    def test_breeding_event_stored_as_general(self):
        cow = self.cow(pregnancy_status='Open')
        event = self.event(cow, 5, event_type='general')
        self.event(cow, 4, event_type='general', title='Hoof trim', data={})
        self.event(cow, 3, event_type='calving', title='Calved', data={'breeding_log_id': 1})
        self.assertEqual(self.rows(cow), [('breeding_event_as_general', {'event_type': 'breeding_status_update'})])
        StatusRepairService.apply([cow.id])
        self.assertEqual(db.session.get(AnimalTimelineEvent, event.id).event_type, 'breeding_status_update')

    def test_only_the_named_cows_are_changed(self):
        first, second = self.cow('A', status='Heifer'), self.cow('B', status='Heifer')
        self.milk(first, 1)
        self.milk(second, 1)
        StatusRepairService.apply([first.id])
        self.assertEqual([db.session.get(Cow, c.id).status for c in (first, second)], ['Lactating', 'Heifer'])
