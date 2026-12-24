"""Turning an income entry that names a buyer into that buyer's payment (POST .../transactions/<id>/convert-to-payment)."""
from __future__ import annotations

from decimal import Decimal

from app import db
from app.models.finance import Customer, Transaction, TransactionAuditLog, TransactionCategory, TransactionType
from app.models.user import Role
from app.utils.clock import utc_now
from tests.base import BaseTestCase
from tests.factories import make_customer


class IncomeToPaymentTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.cira = make_customer(tenant=self.tenant, name='Mama Cira', phone_number='0712000101', account_balance=500)
        db.session.commit()

    def entry(self, **fields):
        row = Transaction(**{
            'tenant_id': self.tenant_id, 'farm_id': self.farm.id, 'customer_id': self.cira.id, 'timestamp': utc_now(),
            'transaction_type': TransactionType.REVENUE, 'category': TransactionCategory.MILK_SALE, 'amount': Decimal('300'),
            'payment_method': 'mpesa', 'recorded_by': self.auth_user.id, **fields})
        db.session.add(row)
        db.session.commit()
        return row.id

    def convert(self, entry_id, headers=None, **body):
        return self.client.post(f'/api/finance/transactions/{entry_id}/convert-to-payment', headers=headers or self.headers, json=body)

    def balance(self):
        db.session.expire_all()
        return db.session.get(Customer, self.cira.id).account_balance

    def test_the_income_is_voided_and_the_payment_lowers_the_balance(self):
        entry_id = self.entry()
        response = self.convert(entry_id, reference_code='QWE123')
        body = response.get_json()
        self.assertEqual(response.status_code, 201, body)
        voided, payment = body['voided_transaction'], body['replacement_transaction']
        self.assertEqual((voided['id'], voided['status'], voided['voided_by'], voided['replacement_transaction_id']),
                         (entry_id, 'VOIDED', self.auth_user.id, payment['id']))
        self.assertTrue(voided['voided_at'] and voided['void_reason'])
        self.assertEqual((payment['transaction_type'], payment['amount'], payment['reference_code'], payment['date'], payment['farm_id']),
                         ('Payment', 300.0, 'QWE123', voided['date'], self.farm.id))
        self.assertTrue(payment['receipt_available'])
        self.assertEqual((body['customer']['account_balance'], self.balance()), (200.0, Decimal('200.00')))
        self.assertEqual({log.action for log in TransactionAuditLog.query.all()}, {'VOIDED_AND_REPLACED', 'CREATED_AS_CORRECTION'})

    def test_a_reference_is_needed_as_for_any_payment(self):
        self.assertEqual(self.convert(self.entry()).status_code, 422)
        self.assertEqual(self.convert(self.entry(payment_method='cash')).status_code, 201)
        self.assertEqual(self.convert(self.entry(reference_code='OLD1')).status_code, 201)  # the entry has its own

    def test_converting_income_keeps_its_mpesa_code_on_the_payment(self):
        response = self.convert(self.entry(reference_code='SLK4H2M9QX'))
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.get_json()['replacement_transaction']['reference_code'], 'SLK4H2M9QX')
        # A code given with the request still wins, as in a payment correction.
        response = self.convert(self.entry(reference_code='OLD2'), reference_code='NEW2')
        self.assertEqual(response.get_json()['replacement_transaction']['reference_code'], 'NEW2')

    def test_refusals_change_nothing(self):
        done = self.entry()
        self.convert(done, reference_code='ONCE')
        for entry_id, status in ((done, 422), (self.entry(customer_id=None), 422), (self.entry(
                transaction_type=TransactionType.DEBIT), 422), (999999, 404)):
            with self.subTest(entry_id=entry_id):
                self.assertEqual(self.convert(entry_id, reference_code='NEXT').status_code, status)
        self.assertEqual((self.balance(), Transaction.query.filter_by(reference_code='NEXT').count()), (Decimal('200.00'), 0))
