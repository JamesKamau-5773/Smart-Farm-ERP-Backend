"""Buyer statements and the farm performance report: figures, limits, scoping and every export format."""
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook

from app import db
from app.models.finance import SalesLedger, Transaction, TransactionCategory, TransactionStatus, TransactionType
from app.models.user import Role
from app.services.demo_access_policy import UNAVAILABLE, denial_for
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_buyer, make_cow, make_customer, make_delivery, make_farm, make_milk_log, make_tenant

CONTENT_TYPES = {
    'pdf': 'application/pdf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'csv': 'text/csv; charset=utf-8',
}
MAGIC = {'pdf': b'%PDF', 'xlsx': b'PK', 'docx': b'PK', 'csv': '﻿'.encode('utf-8')}
APRIL = {'start_date': '2026-04-01', 'end_date': '2026-04-30'}


def _utc(year, month, day, hour=9, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


class ReportExportTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(role=Role.FARMER)

    def _txn(self, *, tenant=None, kind, category, amount, when, status=TransactionStatus.POSTED.value, **fields):
        tenant = tenant or self.tenant
        txn = Transaction(tenant_id=tenant.id, farm_id=self.farm.id if tenant is self.tenant else None,
                          transaction_type=kind, category=category, amount=Decimal(str(amount)),
                          timestamp=when, status=status, **fields)
        db.session.add(txn)
        return txn

    def _payment(self, customer, amount, when, **fields):
        return self._txn(kind=TransactionType.PAYMENT, category=TransactionCategory.PAYMENT, amount=amount,
                         when=when, customer_id=customer.id, **fields)

    def _statement_customer(self):
        """Balance entered at sign-up 150, then sales and payments around April 2026."""
        customer = make_customer(tenant=self.tenant, name='Mama Njeri')
        make_delivery(tenant=self.tenant, customer=customer, day=date(2026, 3, 5), liters=10, price_per_liter=50)
        self._payment(customer, 300, _utc(2026, 3, 20), reference_code='MAR300')
        # 01:30 on 1 April in Nairobi: an April payment although it is still 31 March in UTC.
        self._payment(customer, 50, _utc(2026, 3, 31, 22, 30), reference_code='APR50', payment_method='mpesa')
        make_delivery(tenant=self.tenant, customer=customer, day=date(2026, 4, 10), liters=20, price_per_liter=50)
        self._payment(customer, 200, _utc(2026, 4, 15), reference_code='APR200')
        self._payment(customer, 999, _utc(2026, 4, 16), status=TransactionStatus.VOIDED.value)  # never counted
        make_delivery(tenant=self.tenant, customer=customer, day=date(2026, 5, 2), liters=5, price_per_liter=50)
        self._payment(customer, 100, _utc(2026, 5, 3))
        # What the stored balance is after all of that: 150 + 500 - 300 - 50 + 1000 - 200 + 250 - 100.
        customer.account_balance = Decimal('1250')
        db.session.commit()
        return customer

    def _get(self, path, **params):
        return self.client.get(path, query_string=params, headers=self.headers)

    @staticmethod
    def _figures(body, section_key):
        section = next(s for s in body['sections'] if s['key'] == section_key)
        return {figure['key']: figure['value'] for figure in section['figures']}

    @staticmethod
    def _table(body, table_key):
        return next(t for s in body['sections'] for t in s['tables'] if t['key'] == table_key)


class BuyerStatementTests(ReportExportTestCase):
    def test_opening_running_and_closing_balance(self):
        customer = self._statement_customer()
        response = self._get('/api/reports/buyer-statement', buyer_id=customer.id, **APRIL)
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()

        self.assertEqual(body['buyer'], {'id': customer.id, 'name': 'Mama Njeri'})
        self.assertEqual(body['period'], {'start_date': '2026-04-01', 'end_date': '2026-04-30'})
        self.assertEqual(self._figures(body, 'summary'), {
            'opening_balance': 350.0, 'litres_supplied': 20.0, 'total_charged': 1000.0,
            'total_paid': 250.0, 'closing_balance': 1100.0,
        })
        lines = self._table(body, 'lines')
        self.assertEqual([(row['date'], row['charged'], row['paid'], row['balance']) for row in lines['rows']], [
            ('2026-04-01', None, None, 350.0),       # opening balance
            ('2026-04-01', None, 50.0, 300.0),
            ('2026-04-10', 1000.0, None, 1300.0),
            ('2026-04-15', None, 200.0, 1100.0),
        ])
        self.assertIn('M-Pesa', lines['rows'][1]['details'])
        self.assertEqual(lines['totals']['balance'], 1100.0)
        self.assertEqual((lines['totals']['charged'], lines['totals']['paid']), (1000.0, 250.0))

    def test_whole_history_closes_on_the_stored_balance(self):
        customer = self._statement_customer()
        body = self._get('/api/reports/buyer-statement', buyer_id=customer.id,
                         start_date='2026-01-01', end_date='2026-12-31').get_json()
        figures = self._figures(body, 'summary')
        self.assertEqual((figures['opening_balance'], figures['closing_balance']), (150.0, 1250.0))

    def test_legacy_buyer_statement(self):
        buyer = make_buyer(tenant=self.tenant, name='Brookside Collection')
        db.session.add(SalesLedger(tenant_id=self.tenant.id, buyer_id=buyer.id, date=date(2026, 4, 2),
                                   liters_sold=8, price_per_liter=50, total_amount=400, total_cost=400))
        db.session.commit()
        body = self._get('/api/reports/buyer-statement', buyer_id=buyer.id, **APRIL).get_json()
        figures = self._figures(body, 'summary')
        self.assertEqual((figures['opening_balance'], figures['total_charged'], figures['closing_balance']),
                         (0.0, 400.0, 400.0))

    def test_another_farms_buyer_is_not_found(self):
        other = make_tenant(name='Other farm')
        stranger = make_customer(tenant=other, name='Not yours', phone_number='0712999999')
        db.session.commit()
        response = self._get('/api/reports/buyer-statement', buyer_id=stranger.id, **APRIL)
        self.assertEqual(response.status_code, 404)

    def test_validation(self):
        customer = self._statement_customer()
        cases = [
            ({}, 'buyer_id'),
            ({'buyer_id': customer.id, 'format': 'pptx'}, 'format'),
            ({'buyer_id': customer.id, 'start_date': 'yesterday'}, 'start_date'),
            ({'buyer_id': customer.id, 'start_date': '2026-05-01', 'end_date': '2026-04-01'}, 'end_date'),
        ]
        for params, field in cases:
            with self.subTest(params=params):
                response = self._get('/api/reports/buyer-statement', **params)
                body = response.get_json()
                self.assertEqual((response.status_code, body['code']), (400, 'VALIDATION_ERROR'), body)
                self.assertIn(field, body['fields'])
        unknown = self._get('/api/reports/buyer-statement', buyer_id=customer.id, format='pptx').get_json()
        self.assertEqual(unknown['allowed_formats'], ['json', 'pdf', 'xlsx', 'docx', 'csv'])

    def test_every_format_is_a_file(self):
        customer = self._statement_customer()
        for name, content_type in CONTENT_TYPES.items():
            with self.subTest(format=name):
                response = self._get('/api/reports/buyer-statement', buyer_id=customer.id, format=name, **APRIL)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['Content-Type'], content_type)
                self.assertIn(f'statement_mama_njeri_2026-04-01_2026-04-30.{name}',
                              response.headers['Content-Disposition'])
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertTrue(response.data.startswith(MAGIC[name]))
                self.assertGreater(len(response.data), 200)

    def test_xlsx_totals_match_json(self):
        customer = self._statement_customer()
        body = self._get('/api/reports/buyer-statement', buyer_id=customer.id, **APRIL).get_json()
        workbook = self._get('/api/reports/buyer-statement', buyer_id=customer.id, format='xlsx', **APRIL)
        sheets = load_workbook(BytesIO(workbook.data))
        summary = {row[0]: row[1] for row in sheets['Summary'].iter_rows(values_only=True) if row and row[0]}
        section = next(s for s in body['sections'] if s['key'] == 'summary')
        for figure in section['figures']:
            self.assertEqual(summary[figure['label']], figure['value'], figure['label'])
            self.assertIsInstance(summary[figure['label']], (int, float))
        totals_row = next(row for row in sheets['Transactions'].iter_rows(values_only=True)
                          if row[1] == 'Totals and closing balance')
        self.assertEqual(totals_row[4:7], (1000.0, 250.0, 1100.0))

    def test_csv_has_the_statement_lines(self):
        customer = self._statement_customer()
        response = self._get('/api/reports/buyer-statement', buyer_id=customer.id, format='csv', **APRIL)
        lines = response.data.decode('utf-8-sig').strip().split('\r\n')
        self.assertEqual(lines[0], 'Date,Details,Litres,Price per litre (KES),Charged (KES),Paid (KES),Balance (KES)')
        self.assertEqual(lines[3], '2026-04-10,Milk supplied,20.00,50.00,1000.00,,1300.00')
        self.assertEqual(lines[-1], ',Totals and closing balance,20.00,,1000.00,250.00,1100.00')

    def test_a_manager_without_finance_access_is_refused(self):
        customer = self._statement_customer()
        headers = self.get_auth_headers(role=Role.FARM_MANAGER)  # has the reports page, not finance
        response = self.client.get('/api/reports/buyer-statement', query_string={'buyer_id': customer.id},
                                   headers=headers)
        self.assertEqual(response.status_code, 403)


class FarmPerformanceTests(ReportExportTestCase):
    def _farm_data(self):
        cow = make_cow(tenant=self.tenant)
        make_cow(tenant=self.tenant, tag_number='COW-002')
        make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=100, timestamp=_utc(2026, 3, 10))
        make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=60, timestamp=_utc(2026, 4, 10))
        customer = make_customer(tenant=self.tenant)
        make_delivery(tenant=self.tenant, customer=customer, day=date(2026, 4, 11), liters=40, price_per_liter=50)
        self._txn(kind=TransactionType.REVENUE, category=TransactionCategory.MILK_SALE, amount=2000,
                  when=_utc(2026, 4, 12))
        self._txn(kind=TransactionType.EXPENSE, category=TransactionCategory.FEED_PURCHASE, amount=600,
                  when=_utc(2026, 3, 15))
        self._txn(kind=TransactionType.EXPENSE, category=TransactionCategory.VET_FEES, amount=200,
                  when=_utc(2026, 4, 15))
        # Another farm's records never show.
        other = make_tenant(name='Other farm')
        make_farm(tenant=other, name='Other farm')  # every ledger entry names its farm
        other_cow = make_cow(tenant=other, tag_number='X-1')
        make_milk_log(tenant=other, cow_id=other_cow.id, amount_liters=5000, timestamp=_utc(2026, 4, 10))
        self._txn(tenant=other, kind=TransactionType.EXPENSE, category=TransactionCategory.FEED_PURCHASE,
                  amount=9999, when=_utc(2026, 4, 10))
        db.session.commit()

    def test_figures_and_month_by_month(self):
        self._farm_data()
        response = self._get('/api/reports/farm-performance', start_date='2026-03-01', end_date='2026-04-30')
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertEqual(self._figures(body, 'herd')['active_animals'], 2)
        production = self._figures(body, 'production')
        self.assertEqual((production['litres_produced'], production['litres_sold']), (160.0, 40.0))
        finance = self._figures(body, 'finance')
        self.assertEqual((finance['money_in'], finance['costs'], finance['net_profit']), (2000.0, 800.0, 1200.0))
        costs = self._table(body, 'costs_by_category')
        self.assertEqual([(r['category'], r['amount']) for r in costs['rows']], [('Feed Purchase', 600.0), ('Vet Fees', 200.0)])
        monthly = self._table(body, 'monthly')
        self.assertEqual([(r['month'], r['litres_produced'], r['litres_sold'], r['money_in'], r['costs'])
                          for r in monthly['rows']],
                         [('Mar 2026', 100.0, 0.0, 0.0, 600.0), ('Apr 2026', 60.0, 40.0, 2000.0, 200.0)])
        self.assertEqual(monthly['totals']['net'], 1200.0)
        self.assertIn('gross_margin_per_litre', self._figures(body, 'unit_economics'))
        self.assertEqual(body['footer'], 'Generated from records entered in Maziwa Smart.')

    def test_default_is_the_last_twelve_months(self):
        body = self._get('/api/reports/farm-performance').get_json()
        today = farm_today()
        first = date(today.year - (1 if today.month < 12 else 0), (today.month % 12) + 1, 1)
        self.assertEqual(body['period'], {'start_date': first.isoformat(), 'end_date': today.isoformat()})
        self.assertEqual(len(self._table(body, 'monthly')['rows']), 12)

    def test_at_most_twenty_four_months(self):
        refused = self._get('/api/reports/farm-performance', start_date='2024-01-01', end_date='2026-01-01')
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.get_json()['fields'], {'start_date': 'range_too_long'})
        allowed = self._get('/api/reports/farm-performance', start_date='2024-01-02', end_date='2026-01-01')
        self.assertEqual(allowed.status_code, 200, allowed.get_json())

    def test_unknown_format(self):
        response = self._get('/api/reports/farm-performance', format='html')
        self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'format': 'invalid'}))

    def test_every_format_is_a_file(self):
        self._farm_data()
        for name, content_type in CONTENT_TYPES.items():
            with self.subTest(format=name):
                response = self._get('/api/reports/farm-performance', format=name,
                                     start_date='2026-03-01', end_date='2026-04-30')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['Content-Type'], content_type)
                self.assertIn(f'farm_performance_2026-03-01_2026-04-30.{name}', response.headers['Content-Disposition'])
                self.assertTrue(response.data.startswith(MAGIC[name]))
                self.assertGreater(len(response.data), 200)

    def test_xlsx_totals_match_json(self):
        self._farm_data()
        params = {'start_date': '2026-03-01', 'end_date': '2026-04-30'}
        body = self._get('/api/reports/farm-performance', **params).get_json()
        sheets = load_workbook(BytesIO(self._get('/api/reports/farm-performance', format='xlsx', **params).data))
        self.assertEqual(sheets.sheetnames, ['Herd', 'Milk production', 'Finance', 'Unit economics', 'Month by month'])
        totals = self._table(body, 'monthly')['totals']
        row = next(r for r in sheets['Month by month'].iter_rows(values_only=True) if r[0] == 'Total')
        self.assertEqual(row[1:6], (totals['litres_produced'], totals['litres_sold'], totals['money_in'],
                                    totals['costs'], totals['net']))
        finance = {r[0]: r[1] for r in sheets['Finance'].iter_rows(values_only=True) if r and r[0]}
        self.assertEqual(finance['Money received'], self._figures(body, 'finance')['money_in'])
        self.assertEqual(sheets['Finance'].cell(row=1, column=1).value, 'Farm performance report – Finance')


class DemoExportPolicyTests(BaseTestCase):
    def test_a_demo_may_read_a_report_but_not_download_it(self):
        path = '/api/reports/farm-performance'
        self.assertIsNone(denial_for(method='GET', endpoint='reports.farm_performance_report', path=path))
        self.assertIsNone(denial_for(method='GET', endpoint='reports.farm_performance_report', path=path,
                                     export_format='json'))
        self.assertIs(denial_for(method='GET', endpoint='reports.farm_performance_report', path=path,
                                 export_format='pdf'), UNAVAILABLE)
