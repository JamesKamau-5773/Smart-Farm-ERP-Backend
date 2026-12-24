"""BR-002 and BR-012: buyer totals are summed on the server, never in the browser."""
from datetime import date
from decimal import Decimal

from app import db
from app.models.finance import SalesLedger
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_buyer, make_customer, make_delivery

PERIOD = {'start_date': '2026-11-01', 'end_date': '2026-11-30'}


class CustomerListSummaryTestCase(BaseTestCase):

    def test_outstanding_counts_positive_balances_only(self):
        for name, phone, balance in (('Mama Njeri', '0712000101', '100.50'), ('Hotel', '0712000102', '-20'),
                                     ('School', '0712000103', '0')):
            make_customer(tenant=self.tenant, name=name, phone_number=phone, account_balance=Decimal(balance))
        db.session.commit()
        body = self.client.get('/api/finance/customers', headers=self.get_auth_headers(Role.FARMER)).get_json()
        self.assertEqual(body['summary'], {'customer_count': 3, 'total_outstanding_kes': '100.50', 'settled_count': 2,
                                           'unknown_balance_count': 0, 'archived_outstanding_kes': '0.00'})

    def test_an_empty_list_sums_to_zero(self):
        body = self.client.get('/api/finance/customers', headers=self.get_auth_headers(Role.FARMER)).get_json()
        self.assertEqual(body['summary'], {'customer_count': 0, 'total_outstanding_kes': '0.00', 'settled_count': 0,
                                           'unknown_balance_count': 0, 'archived_outstanding_kes': '0.00'})


class BuyerPerformanceTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.njeri = make_customer(tenant=self.tenant, name='Mama Njeri', phone_number='0712000101',
                                   account_balance=Decimal('500'))
        self.hotel = make_customer(tenant=self.tenant, name='Hotel', phone_number='0712000102',
                                   account_balance=Decimal('-200'))
        make_delivery(tenant=self.tenant, customer=self.njeri, day=date(2026, 11, 20), liters=10, price_per_liter=50)
        make_delivery(tenant=self.tenant, customer=self.hotel, day=date(2026, 11, 20), liters=4, price_per_liter=60)
        make_delivery(tenant=self.tenant, customer=self.hotel, day=date(2026, 11, 21), liters=2, price_per_liter=60)
        db.session.commit()

    def _report(self, query):
        return self.client.get(f'/api/reports/buyer-performance?{query}', headers=self.headers)

    def test_several_buyers_are_combined_by_day(self):
        for query in (f'buyer_id={self.njeri.id},{self.hotel.id}', f'buyer_id={self.njeri.id}&buyer_id={self.hotel.id}',
                      f'buyer_id={self.njeri.id},{self.hotel.id},{self.njeri.id}'):
            response = self._report(f'{query}&start_date=2026-11-01&end_date=2026-11-30')
            self.assertEqual(response.status_code, 200, response.get_json())
            body = response.get_json()
            self.assertIsNone(body['buyer'])
            self.assertEqual([b['id'] for b in body['buyers']], [self.njeri.id, self.hotel.id])
            self.assertEqual(body['summary'], {'milk_delivered_liters': 16.0, 'revenue_kes': 860.0,
                                               'amount_paid_kes': 0.0, 'outstanding_balance_kes': 500.0})
            self.assertEqual(body['daily_records'], [
                {'date': '2026-11-21', 'milk_delivered_liters': 2.0, 'revenue_kes': 120.0, 'amount_paid_kes': 0.0},
                {'date': '2026-11-20', 'milk_delivered_liters': 14.0, 'revenue_kes': 740.0, 'amount_paid_kes': 0.0},
            ])

    def test_one_buyer_keeps_its_answer(self):
        body = self._report(f'buyer_id={self.hotel.id}&start_date=2026-11-01&end_date=2026-11-30').get_json()
        self.assertEqual(body['buyer'], {'id': self.hotel.id, 'name': 'Hotel'})
        self.assertEqual(body['summary']['outstanding_balance_kes'], -200.0)
        self.assertEqual(body['buyers'], [{'id': self.hotel.id, 'name': 'Hotel', 'outstanding_balance_kes': -200.0}])

    def test_bad_and_unknown_ids(self):
        for query, reason in (('buyer_id=', 'required'), ('buyer_id=1,x', 'invalid'),
                              ('buyer_id=' + ','.join(str(i) for i in range(1, 102)), 'too_large')):
            body = self._report(query).get_json()
            self.assertEqual((body['code'], body['fields']), ('VALIDATION_ERROR', {'buyer_id': reason}), query)
        missing = self._report(f'buyer_id={self.njeri.id},99999')
        self.assertEqual((missing.status_code, missing.get_json()['details']), (404, {'missing_ids': [99999]}))

    def test_without_dates_the_period_is_open(self):
        # Before Phase 1c a missing start_date or end_date was a 500.
        body = self._report(f'buyer_id={self.njeri.id},{self.hotel.id}').get_json()
        self.assertEqual(body['summary']['milk_delivered_liters'], 16.0)
        self.assertEqual(self._report(f'buyer_id={self.hotel.id}&start_date=2026-11-21').get_json()['summary']['revenue_kes'], 120.0)


class LegacyBuyerBalanceTestCase(BaseTestCase):

    def test_outstanding_is_what_the_ledger_still_owes(self):
        buyer = make_buyer(tenant=self.tenant)
        db.session.add(SalesLedger(tenant_id=self.tenant.id, buyer_id=buyer.id, date=date(2026, 11, 20), liters_sold=20,
                                   price_per_liter=50, total_amount=1000, total_cost=1000, amount_paid=400,
                                   payment_status='PARTIALLY_PAID'))
        db.session.commit()
        response = self.client.get(f'/api/reports/buyer-performance?buyer_id={buyer.id}&start_date=2026-11-01'
                                   '&end_date=2026-11-30', headers=self.get_auth_headers(Role.FARMER))
        # Before Phase 1c this was 1000.0: the sales' full amount, ignoring the 400 paid.
        self.assertEqual(response.get_json()['summary']['outstanding_balance_kes'], 600.0)

    def test_the_buyer_list_and_the_report_agree(self):
        """BR-040 (resolved in Phase 1c): both answers use the ledger's outstanding rule."""
        headers = self.get_auth_headers(Role.FARMER)
        buyer = make_buyer(tenant=self.tenant, name='Kaptembwo Dairy Cooperative')
        for day, total, paid, status in ((20, 1000, 400, 'PARTIALLY_PAID'), (21, 500, 500, 'PAID'), (22, 300, 0, 'UNPAID')):
            db.session.add(SalesLedger(tenant_id=self.tenant.id, buyer_id=buyer.id, date=date(2026, 11, day),
                                       liters_sold=10, price_per_liter=50, total_amount=total, total_cost=total,
                                       amount_paid=paid, payment_status=status))
        db.session.commit()
        listed = {b['id']: b['current_balance'] for b in self.client.get('/api/buyers', headers=headers).get_json()}
        report = self.client.get(f'/api/reports/buyer-performance?buyer_id={buyer.id}&start_date=2026-11-01'
                                 '&end_date=2026-11-26', headers=headers).get_json()
        self.assertEqual(listed[buyer.id], 900.0)
        self.assertEqual(report['summary']['outstanding_balance_kes'], listed[buyer.id])
        self.assertEqual(report['buyers'][0]['outstanding_balance_kes'], listed[buyer.id])
