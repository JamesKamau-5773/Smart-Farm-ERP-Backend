"""days_post_ai, the return-to-heat (21 days) and pregnancy check (45 days) flags, and the herd counts."""
from datetime import date, datetime, timedelta, timezone

from app import db
from app.models.finance import SalesLedger
from app.models.livestock import BreedingLog
from app.models.user import Role
from app.services.reproduction_service import ReproductionService
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_buyer, make_cow, make_customer, make_delivery, make_milk_log, make_tenant


class InseminationTimingRuleTests(BaseTestCase):
    def test_the_rule(self):
        ai = date(2026, 1, 1)
        cases = [  # (days after AI, status) -> (return to heat due, pregnancy check due)
            (20, 'Pending', False, False),
            (21, 'Pending', True, False),
            (44, 'Pending', True, False),
            (45, 'Pending', False, True),
            (90, 'Pending', False, True),
            (30, 'Failed', False, False),
            (60, 'Pregnant', False, False),
        ]
        for days, status, heat_due, check_due in cases:
            with self.subTest(days=days, status=status):
                timing = ReproductionService.insemination_timing(ai, status, ai + timedelta(days=days))
                self.assertEqual(timing['days_post_ai'], days)
                self.assertEqual((timing['return_to_heat_check_due'], timing['pregnancy_check_due']), (heat_due, check_due))
                self.assertEqual(timing['return_to_heat_check_date'], '2026-01-22')
        self.assertEqual(ReproductionService.insemination_timing(None, 'Pending')['days_post_ai'], None)

    def test_milestones_use_the_constants(self):
        milestones = ReproductionService.calculate_milestones(date(2026, 1, 1))
        self.assertEqual(milestones['return_to_heat_check_date'], date(2026, 1, 22))
        self.assertEqual(milestones['pregnancy_check_date'], date(2026, 2, 15))


class BreedingListTimingTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(role=Role.FARMER)
        self.today = farm_today()

    def _log(self, days_ago, status='Pending', tenant=None, tag=None):
        tenant = tenant or self.tenant
        cow = make_cow(tenant=tenant, tag_number=tag or f'T{tenant.id}-{days_ago}-{status}')
        log = BreedingLog(tenant_id=tenant.id, cow_id=cow.id, status=status,
                          insemination_date=self.today - timedelta(days=days_ago))
        db.session.add(log)
        db.session.flush()
        return log

    def test_every_row_has_days_post_ai_and_flags_and_the_herd_counts(self):
        logs = {days: self._log(days) for days in (10, 21, 44, 45)}
        self._log(50, 'Pregnant')   # outcome recorded: never due
        self._log(60, 'Failed')
        other = make_tenant(name='Other farm')
        self._log(50, tenant=other)  # another farm's cow: never counted
        db.session.commit()

        body = self.client.get('/api/breeding', headers=self.headers).get_json()
        self.assertEqual(body['summary'], {'return_to_heat_check_due_count': 2, 'pregnancy_check_due_count': 1})
        rows = {row['id']: row for row in body['items']}
        self.assertEqual(len(rows), 6)
        for row in rows.values():
            self.assertIsInstance(row['days_post_ai'], int)
        expected = {10: (False, False), 21: (True, False), 44: (True, False), 45: (False, True)}
        for days, (heat_due, check_due) in expected.items():
            row = rows[logs[days].id]
            self.assertEqual(row['days_post_ai'], days)
            self.assertEqual((row['return_to_heat_check_due'], row['pregnancy_check_due']), (heat_due, check_due))

        # The counts are herd-wide, whatever the page or status filter.
        page = self.client.get('/api/breeding?per_page=1&status=pregnant', headers=self.headers).get_json()
        self.assertEqual(page['summary'], body['summary'])
        self.assertEqual(len(page['items']), 1)

    def test_the_pending_list_is_filtered_with_a_true_total_past_one_page(self):
        pending = {self._log(days).id for days in range(1, 24)}  # 23: more than one page of 20
        for days in (50, 60, 70):
            self._log(days, 'Pregnant')
            self._log(days, 'Failed')
        self._log(5, tenant=make_tenant(name='Other farm'))  # another farm's: never listed or counted
        db.session.commit()

        for url in ('/api/breeding', '/api/operations/breeding-logs'):
            with self.subTest(url=url):
                pages = [self.client.get(f'{url}?status=pending&per_page=20&page={page}', headers=self.headers).get_json()
                         for page in (1, 2)]
                self.assertEqual([len(page['items']) for page in pages], [20, 3])
                self.assertEqual([page['meta']['total'] for page in pages], [23, 23])
                self.assertEqual({row['id'] for page in pages for row in page['items']}, pending)

    def test_create_and_outcome_responses_carry_the_fields(self):
        cow = make_cow(tenant=self.tenant, tag_number='AI-1')
        db.session.commit()
        ai_date = (self.today - timedelta(days=45)).isoformat()
        created = self.client.post('/api/operations/breeding-logs', headers=self.headers, json={
            'cow_id': cow.id, 'provided_by': 'VET', 'external_sire_code': 'FR-1', 'insemination_date': ai_date,
        })
        self.assertEqual(created.status_code, 201, created.get_json())
        payload = created.get_json()
        self.assertEqual((payload['days_post_ai'], payload['pregnancy_check_due']), (45, True))
        self.assertEqual(payload['pregnancy_check_date'], self.today.isoformat())

        outcome = self.client.patch(f"/api/v1/breeding/insemination/{payload['id']}/outcome",
                                    headers=self.headers, json={'status': 'Pregnant'})
        self.assertEqual(outcome.status_code, 200, outcome.get_json())
        result = outcome.get_json()
        self.assertEqual(result['days_post_ai'], 45)
        self.assertEqual((result['return_to_heat_check_due'], result['pregnancy_check_due']), (False, False))


class MilkInventoryGroupTests(BaseTestCase):
    """30 Mar 2026 is a Monday (ISO week 14); 6 Apr starts week 15."""

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(role=Role.FARMER)
        cow = make_cow(tenant=self.tenant)
        for day, litres in ((date(2026, 3, 30), 100), (date(2026, 4, 1), 50), (date(2026, 4, 6), 40)):
            make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=litres, is_saleable=True,
                          timestamp=datetime(day.year, day.month, day.day, 6, tzinfo=timezone.utc))
        make_delivery(tenant=self.tenant, customer=make_customer(tenant=self.tenant), day=date(2026, 4, 1),
                      liters=30, price_per_liter=50)
        buyer = make_buyer(tenant=self.tenant)
        db.session.add(SalesLedger(tenant_id=self.tenant.id, buyer_id=buyer.id, date=date(2026, 4, 6),
                                   liters_sold=20, price_per_liter=50, total_amount=1000, total_cost=1000))
        other = make_tenant(name='Other farm')
        other_cow = make_cow(tenant=other, tag_number='X-1')
        make_milk_log(tenant=other, cow_id=other_cow.id, amount_liters=999, is_saleable=True,
                      timestamp=datetime(2026, 4, 1, 6, tzinfo=timezone.utc))
        db.session.commit()

    def _report(self, **params):
        response = self.client.get('/api/reports/milk-inventory', headers=self.headers,
                                   query_string={'start_date': '2026-03-30', 'end_date': '2026-04-06', **params})
        return response

    @staticmethod
    def _rows(body):
        return [(g['key'], g['start_date'], g['end_date'], g['total_produced'], g['total_sold'], g['total_unsold'])
                for g in body['groups']]

    def test_day_is_the_default(self):
        body = self._report().get_json()
        self.assertEqual(body['group_by'], 'day')
        self.assertEqual(self._rows(body), [
            ('2026-04-06', '2026-04-06', '2026-04-06', 40.0, 20.0, 20.0),
            ('2026-04-01', '2026-04-01', '2026-04-01', 50.0, 30.0, 20.0),
            ('2026-03-30', '2026-03-30', '2026-03-30', 100.0, 0.0, 100.0),
        ])
        self.assertEqual(len(body['daily_records']), 3)  # the existing field is unchanged
        self.assertEqual(body['summary']['total_produced'], 190.0)

    def test_week(self):
        body = self._report(group_by='week').get_json()
        self.assertEqual(self._rows(body), [
            ('2026-W15', '2026-04-06', '2026-04-06', 40.0, 20.0, 20.0),
            ('2026-W14', '2026-03-30', '2026-04-05', 150.0, 30.0, 120.0),
        ])

    def test_month(self):
        body = self._report(group_by='month').get_json()
        self.assertEqual(self._rows(body), [
            ('2026-04', '2026-04-01', '2026-04-06', 90.0, 50.0, 40.0),
            ('2026-03', '2026-03-30', '2026-03-31', 100.0, 0.0, 100.0),
        ])
        self.assertEqual(body['groups'][0]['label'], 'Apr 2026')
        summary = body['summary']
        self.assertEqual((summary['total_produced'], summary['total_sold'], summary['total_unsold']), (190.0, 50.0, 140.0))
        self.assertEqual(sum(g['total_produced'] for g in body['groups']), summary['total_produced'])

    def test_unknown_group_by(self):
        response = self._report(group_by='year')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['fields'], {'group_by': 'invalid'})
