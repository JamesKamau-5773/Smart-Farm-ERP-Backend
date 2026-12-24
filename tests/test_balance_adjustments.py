"""Correcting a buyer's balance: a ledger entry with a reason, never an edit of the balance (deliveries.md)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app import db
from app.models.finance import Customer, Transaction, TransactionAuditLog
from app.models.user import Role
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_customer, make_tenant

CUSTOMERS = '/api/finance/customers'
OPENING, WRONG_PAYMENT, OTHER = 'opening_balance', 'payment_entered_wrongly', 'other'


class AdjustmentTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.owner = self.auth_user
        self.owner.name = 'Wanjiku Kamau'
        self.day = farm_today()
        self.cira = make_customer(tenant=self.tenant, name='Mama Cira', phone_number='0712000101', account_balance=500,
                                  agreed_rate_per_liter=60)
        db.session.commit()

    def adjust(self, customer_id=None, headers=None, **body):
        return self.client.post(f'{CUSTOMERS}/{customer_id or self.cira.id}/adjustments', headers=headers or self.headers, json={
            'amount': 200, 'date': self.day.isoformat(), 'reason': OPENING, **body})

    def balance(self, customer_id=None):
        db.session.expire_all()
        return db.session.get(Customer, customer_id or self.cira.id).account_balance

    def statement(self, customer_id=None, start=None, end=None):
        body = self.client.get('/api/reports/buyer-statement', headers=self.headers, query_string={
            'buyer_id': customer_id or self.cira.id, 'start_date': (start or self.day).isoformat(),
            'end_date': (end or self.day).isoformat()}).get_json()
        figures = {figure['key']: figure['value'] for figure in body['sections'][0]['figures']}
        return figures, body['sections'][1]['tables'][0]

    def history(self, customer_id=None):
        return self.client.get('/api/finance/ledger', headers=self.headers, query_string={
            'customer_id': customer_id or self.cira.id}).get_json()['items']


class AdjustmentTests(AdjustmentTestCase):
    def test_up_and_down_change_the_balance_and_say_who_and_why(self):
        for amount, kind, balance in ((200, 'Debit', 700.0), (-50.25, 'Credit', 649.75)):
            with self.subTest(amount=amount):
                response = self.adjust(amount=amount, reason=OTHER, note=' Typed 250 ')
                body = response.get_json()
                self.assertEqual(response.status_code, 201, body)
                self.assertEqual(body['customer']['account_balance'], balance)
                entry = body['transaction']
                self.assertEqual((entry['transaction_type'], entry['amount'], entry['date'], entry['customer_id'], entry['status']),
                                 (kind, abs(amount), self.day.isoformat(), self.cira.id, 'POSTED'))
                self.assertEqual(entry['description'], 'Balance adjustment: Other – Typed 250')
                self.assertEqual(entry['adjustment'], {
                    'reason': OTHER, 'note': 'Typed 250', 'amount': float(amount),
                    'recorded_by': {'id': self.owner.id, 'name': 'Wanjiku Kamau'}})
                self.assertEqual(self.history()[0], entry)
                audit = TransactionAuditLog.query.filter_by(transaction_id=entry['id']).one()
                self.assertEqual((audit.action, audit.performed_by, audit.details['reason'], audit.details['new_balance']),
                                 ('BALANCE_ADJUSTED', self.owner.id, OTHER, f'{balance:.2f}'))
        self.assertEqual(self.balance(), Decimal('649.75'))
        self.assertEqual(Transaction.query.filter_by(customer_id=self.cira.id).count(), 2)

    def test_the_statement_shows_it_and_still_adds_up(self):
        day_before = self.day - timedelta(days=1)
        self.client.post('/api/finance/deliveries', headers=self.headers, json={
            'customer_id': self.cira.id, 'date': self.day.isoformat(), 'liters_delivered': 5})
        self.client.post(f'{CUSTOMERS}/{self.cira.id}/payments', headers=self.headers, json={'amount': 100, 'payment_method': 'cash'})
        self.adjust(amount=-40, reason=OTHER, note='Spilt milk')
        self.adjust(amount=70, date=day_before.isoformat())
        figures, lines = self.statement()
        self.assertEqual(figures, {'opening_balance': 570.0, 'litres_supplied': 5.0, 'total_charged': 300.0, 'total_paid': 100.0,
                                   'total_adjusted': -40.0, 'closing_balance': 730.0})
        self.assertEqual([(row['charged'], row['paid'], row['adjusted'], row['balance']) for row in lines['rows']],
                         [(None, None, None, 570.0), (300.0, None, None, 870.0), (None, 100.0, None, 770.0), (None, None, -40.0, 730.0)])
        self.assertEqual(lines['rows'][-1]['details'], 'Balance adjustment: Other – Spilt milk (by Wanjiku Kamau)')
        self.assertEqual(lines['totals']['adjusted'], -40.0)
        self.assertIn('adjusted', [column['key'] for column in lines['columns']])
        earlier, _ = self.statement(start=day_before, end=day_before)
        self.assertEqual((earlier['opening_balance'], earlier['total_adjusted'], earlier['closing_balance']), (500.0, 70.0, 570.0))

    def test_a_statement_without_one_is_as_before(self):
        figures, lines = self.statement()
        self.assertNotIn('total_adjusted', figures)
        self.assertNotIn('adjusted', [column['key'] for column in lines['columns']])

    def test_a_new_buyers_opening_balance_works_the_same_way(self):
        new = self.client.post(CUSTOMERS, headers=self.headers, json={'name': 'Kiosk', 'phone_number': '0712000199'}).get_json()['id']
        response = self.adjust(new, amount=1500, reason=OPENING)
        self.assertEqual((response.status_code, response.get_json()['customer']['account_balance']), (201, 1500.0))
        self.assertEqual(response.get_json()['transaction']['category'], 'Opening Balance')
        self.assertEqual(self.history(new)[0]['adjustment']['reason'], OPENING)
        figures, lines = self.statement(new)
        self.assertEqual((figures['opening_balance'], figures['total_adjusted'], figures['closing_balance']), (0.0, 1500.0, 1500.0))
        self.assertEqual(lines['rows'][1]['details'], 'Balance adjustment: Opening balance (by Wanjiku Kamau)')

    def test_it_counts_as_neither_income_nor_a_payment(self):
        self.adjust(amount=-100)
        summary = self.client.get('/api/finance/ledger', headers=self.headers).get_json()['summary']
        self.assertEqual((summary['total_income'], summary['total_amount_paid'], summary['total_costs']), (0.0, 0.0, 0.0))

    def test_an_older_payment_entered_wrongly_still_reads(self):
        old = Transaction(tenant_id=self.tenant_id, farm_id=self.farm.id, customer_id=self.cira.id, transaction_type='CREDIT',
                          category='OTHER', amount=Decimal('50'), adjustment_reason=WRONG_PAYMENT, adjustment_note='Typed 550',
                          description='Balance adjustment: Payment entered wrongly – Typed 550', recorded_by=self.owner.id)
        db.session.add(old)
        db.session.commit()
        entry = self.history()[0]
        self.assertEqual((entry['id'], entry['adjustment']['reason'], entry['adjustment']['amount'], entry['adjustment']['note']),
                         (old.id, WRONG_PAYMENT, -50.0, 'Typed 550'))
        _, lines = self.statement()
        self.assertEqual(lines['rows'][-1]['details'], 'Balance adjustment: Payment entered wrongly – Typed 550 (by Wanjiku Kamau)')

    def test_a_repeated_request_with_the_same_key_adjusts_once(self):
        headers = {**self.headers, 'Idempotency-Key': 'adjust-cira-once'}
        self.assertEqual([self.adjust(headers=headers).status_code for _ in range(2)], [201, 201])
        self.assertEqual(self.balance(), Decimal('700.00'))


class RefusalTests(AdjustmentTestCase):
    def assert_nothing_saved(self):
        self.assertEqual(self.balance(), Decimal('500.00'))
        self.assertEqual((Transaction.query.count(), TransactionAuditLog.query.count()), (0, 0))

    def test_each_wrong_field_is_named_and_nothing_is_saved(self):
        tomorrow = (self.day + timedelta(days=1)).isoformat()
        for body, fields in (
            ({'reason': None}, {'reason': 'required'}), ({'reason': ''}, {'reason': 'required'}),
            ({'reason': 'because'}, {'reason': 'invalid'}), ({'reason': ['other']}, {'reason': 'invalid'}),
            ({'reason': OTHER}, {'note': 'required'}), ({'reason': OTHER, 'note': '  '}, {'note': 'required'}),
            ({'note': 'x' * 256}, {'note': 'too_long'}), ({'note': 5}, {'note': 'invalid'}),
            ({'amount': None}, {'amount': 'required'}), ({'amount': 0}, {'amount': 'invalid'}),
            ({'amount': 'ten'}, {'amount': 'invalid'}), ({'amount': True}, {'amount': 'invalid'}),
            ({'amount': 'NaN'}, {'amount': 'invalid'}), ({'amount': '1.005'}, {'amount': 'too_many_decimals'}),
            ({'amount': -(10 ** 8)}, {'amount': 'too_large'}), ({'amount': 99999999}, {'amount': 'too_large'}),
            ({'date': None}, {'date': 'required'}), ({'date': 'today'}, {'date': 'invalid'}), ({'date': tomorrow}, {'date': 'in_future'}),
            ({'amount': None, 'date': None, 'reason': None}, dict.fromkeys(('amount', 'date', 'reason'), 'required')),
        ):
            with self.subTest(body=body):
                response = self.adjust(**body)
                self.assertEqual((response.status_code, response.get_json()['code'], response.get_json().get('fields')),
                                 (400, 'VALIDATION_ERROR', fields))
        self.assert_nothing_saved()

    def test_a_payment_entered_wrongly_is_corrected_on_the_payment_instead(self):
        response = self.adjust(amount=-50, reason=WRONG_PAYMENT, note='Typed 550')
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['fields']), (400, 'VALIDATION_ERROR', {'reason': 'use_payment_correction'}))
        self.assertIn('/api/finance/transactions/<id>/corrections', body['error'])
        self.assert_nothing_saved()

    def test_another_farms_buyer_is_not_found(self):
        stranger = make_customer(tenant=make_tenant(name='Other Farm'), name='Stranger', phone_number='0712000177', account_balance=90)
        db.session.commit()
        self.assertEqual(self.adjust(stranger.id).status_code, 404)
        self.assertEqual(self.balance(stranger.id), Decimal('90.00'))
        self.assert_nothing_saved()

    def test_the_same_people_as_recording_a_payment(self):
        may = set()
        roles = (Role.FARMER, Role.FARM_ADMIN, Role.ADMIN, Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET)
        for number, role in enumerate(roles, start=1):
            self.client.environ_base['REMOTE_ADDR'] = f'10.66.0.{number}'  # sign-ins are limited per address
            headers = self.headers if role == Role.FARMER else self.get_auth_headers(role)
            self.client.delete_cookie('access_token_cookie')
            user = self.owner if role == Role.FARMER else self.auth_user
            for pages in (None, [], ['customers']):  # None: the role's own pages
                user.page_access = pages
                db.session.commit()
                paid = self.client.post(f'{CUSTOMERS}/{self.cira.id}/payments', headers=headers, json={}).status_code != 403
                adjusted = self.adjust(headers=headers, reason=None).status_code != 403
                with self.subTest(role=role, pages=pages):
                    self.assertEqual(adjusted, paid)
                if adjusted and pages is None:
                    may.add(role)
        self.assertEqual(may, {Role.FARMER, Role.FARM_ADMIN, Role.ADMIN, Role.FARM_MANAGER})
        self.assert_nothing_saved()



class PreviewTests(AdjustmentTestCase):
    def preview(self, customer_id=None, headers=None, **query):
        return self.client.get(f'{CUSTOMERS}/{customer_id or self.cira.id}/adjustments/preview',
                               headers=headers or self.headers, query_string=query)

    def test_the_preview_equals_what_saving_stores_and_saves_nothing(self):
        for saved_count, change in enumerate(({'amount': 200}, {'amount': '50.25', 'direction': 'less'}, {'amount': -100},
                                              {'amount': 30, 'direction': 'more'})):
            with self.subTest(change=change):
                before = self.balance()
                response = self.preview(**change)
                body = response.get_json()
                self.assertEqual(response.status_code, 200, body)
                self.assertEqual((Transaction.query.count(), self.balance()), (saved_count, before))
                self.assertEqual((body['customer_id'], body['current_balance']), (self.cira.id, float(before)))
                self.assertEqual(body['new_balance'], float(before) + body['amount'])
                self.assertEqual(body['direction'], 'more' if body['amount'] > 0 else 'less')
                saved = self.adjust(**change)
                self.assertEqual(saved.status_code, 201, saved.get_json())
                self.assertEqual((saved.get_json()['customer']['account_balance'], float(self.balance())),
                                 (body['new_balance'], body['new_balance']))

    def test_refusals_match_saving_and_save_nothing(self):
        for query, fields in (
            ({}, {'amount': 'required'}), ({'amount': 0}, {'amount': 'invalid'}),
            ({'amount': 5, 'direction': 'sideways'}, {'direction': 'invalid'}),
            ({'amount': -5, 'direction': 'less'}, {'amount': 'must_be_positive'}),
            ({'amount': 99999999}, {'amount': 'too_large'}),
        ):
            with self.subTest(query=query):
                previewed = self.preview(**query).get_json()
                saved = self.adjust(amount=query.get('amount'), direction=query.get('direction')).get_json()
                self.assertEqual((previewed['code'], previewed.get('fields')), ('VALIDATION_ERROR', fields))
                self.assertEqual((saved['code'], saved.get('fields')), ('VALIDATION_ERROR', fields))
        stranger = make_customer(tenant=make_tenant(name='Other Farm'), name='Stranger', phone_number='0712000177')
        db.session.commit()
        self.assertEqual(self.preview(stranger.id, amount=5).status_code, 404)
        self.assertEqual(self.preview(headers=self.get_auth_headers(Role.FARM_HAND), amount=5).status_code, 403)
        self.assertEqual((Transaction.query.count(), self.balance()), (0, Decimal('500.00')))
