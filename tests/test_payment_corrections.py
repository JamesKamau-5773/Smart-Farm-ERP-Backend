"""Correcting or cancelling a buyer's payment entered wrongly (POST .../transactions/<id>/corrections and .../cancel)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy.exc import IntegrityError

from app import db
from app.models.finance import Customer, Receipt, Transaction, TransactionAuditLog, TransactionCategory, TransactionType
from app.models.user import Role
from app.utils.clock import farm_today, utc_now
from tests.base import BaseTestCase
from tests.factories import make_customer, make_farm, make_tenant

FINANCE = '/api/finance'


class PaymentCorrectionTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.cira = make_customer(tenant=self.tenant, name='Mama Cira', phone_number='0712000101', account_balance=1000)
        db.session.commit()

    def pay(self, amount, reference='QWE111', method='mpesa'):
        response = self.client.post(f'{FINANCE}/customers/{self.cira.id}/payments', headers=self.headers, json={
            'amount': amount, 'payment_method': method, 'reference_code': reference})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['transaction']['id']

    def correct(self, entry_id, headers=None, void_reason='Typed 5000 for 500', **replacement):
        return self.client.post(f'{FINANCE}/transactions/{entry_id}/corrections', headers=headers or self.headers,
                                json={'void_reason': void_reason, 'replacement': replacement})

    def cancel(self, entry_id, headers=None, void_reason='Never paid'):
        return self.client.post(f'{FINANCE}/transactions/{entry_id}/cancel', headers=headers or self.headers,
                                json={'void_reason': void_reason})

    def balance(self):
        db.session.expire_all()
        return db.session.get(Customer, self.cira.id).account_balance

    def income(self):
        summary = self.client.get(f'{FINANCE}/ledger', headers=self.headers).get_json()['summary']
        return summary['total_income'], summary['total_amount_paid']


class CorrectionTests(PaymentCorrectionTestCase):
    def test_the_right_amount_leaves_the_right_balance_and_income_with_both_entries_linked(self):
        entry_id = self.pay(5000)
        self.assertEqual((self.balance(), self.income()), (Decimal('-4000.00'), (5000.0, 5000.0)))
        response = self.correct(entry_id, amount=500)
        body = response.get_json()
        self.assertEqual(response.status_code, 201, body)
        voided, payment = body['voided_transaction'], body['replacement_transaction']
        self.assertEqual((voided['id'], voided['status'], voided['voided_by'], voided['void_reason'], voided['replacement_transaction_id']),
                         (entry_id, 'VOIDED', self.auth_user.id, 'Typed 5000 for 500', payment['id']))
        self.assertTrue(voided['voided_at'])
        self.assertEqual((payment['transaction_type'], payment['amount'], payment['status'], payment['corrected_from_transaction_id'],
                          payment['customer_id'], payment['date'], payment['farm_id']),
                         ('Payment', 500.0, 'POSTED', entry_id, self.cira.id, voided['date'], self.farm.id))
        # Voiding released the M-Pesa code, so the replacement keeps it; the voided entry still shows it.
        self.assertEqual((voided['reference_code'], payment['reference_code']), ('QWE111', 'QWE111'))
        self.assertTrue(payment['receipt_available'])
        self.assertEqual((body['customer']['account_balance'], self.balance()), (500.0, Decimal('500.00')))
        self.assertEqual(self.income(), (500.0, 500.0))
        receipts = {receipt.transaction_id: receipt.status for receipt in Receipt.query.all()}
        self.assertEqual(receipts, {entry_id: 'VOIDED', payment['id']: 'ISSUED'})
        audit = TransactionAuditLog.query.filter_by(transaction_id=entry_id, action='VOIDED_AND_REPLACED').one()
        self.assertEqual((audit.performed_by, audit.details['previous_amount'], audit.details['replacement_amount'],
                          audit.details['previous_reference'], audit.details['new_balance']),
                         (self.auth_user.id, '5000.00', '500.00', 'QWE111', '500.00'))
        self.assertEqual(TransactionAuditLog.query.filter_by(transaction_id=payment['id']).one().action, 'CREATED_AS_CORRECTION')

    def test_the_right_date_or_reference(self):
        yesterday = farm_today() - timedelta(days=1)
        payment = self.correct(self.pay(300), date=yesterday.isoformat(), reference_code=' QWE222 ').get_json()['replacement_transaction']
        self.assertEqual((payment['date'], payment['reference_code'], payment['amount']), (yesterday.isoformat(), 'QWE222', 300.0))
        self.assertEqual(self.balance(), Decimal('700.00'))

    def test_refusals_change_nothing(self):
        entry_id = self.pay(300)
        expense = Transaction(tenant_id=self.tenant_id, farm_id=self.farm.id, transaction_type=TransactionType.EXPENSE,
                              category=TransactionCategory.FEED_PURCHASE, amount=Decimal('80'), timestamp=utc_now())
        db.session.add(expense)
        db.session.commit()
        self.pay(10, reference='USED1')
        tomorrow = (farm_today() + timedelta(days=1)).isoformat()
        for label, response, status in (
            ('no reason', self.correct(entry_id, void_reason='  ', amount=30), 422),
            ('nothing changes', self.correct(entry_id, amount=300, reference_code='QWE111'), 422),
            ('a payment keeps its category', self.correct(entry_id, amount=30, category='Milk Sale'), 422),
            ('date in the future', self.correct(entry_id, date=tomorrow), 422),
            ('amount 0', self.correct(entry_id, amount=0), 422),
            ('a reference used before', self.correct(entry_id, reference_code='USED1'), 422),
            ('an expense has no date to correct', self.correct(expense.id, date=farm_today().isoformat()), 422),
            ('not found', self.correct(999999, amount=30), 404),
            ('staff without ledger.correct', self.correct(entry_id, headers=self.get_auth_headers(Role.FARM_HAND), amount=30), 403),
        ):
            with self.subTest(label):
                self.assertEqual(response.status_code, status, response.get_json())
        self.assertEqual(self.balance(), Decimal('690.00'))
        self.assertEqual(db.session.get(Transaction, entry_id).status, 'POSTED')

    def test_the_replacement_keeps_the_mpesa_code_and_two_live_entries_cannot_share_it(self):
        entry_id = self.pay(5000, reference='QWE111')
        payment = self.correct(entry_id, amount=500).get_json()['replacement_transaction']
        self.assertEqual(payment['reference_code'], 'QWE111')
        refused = self.client.post(f'{FINANCE}/customers/{self.cira.id}/payments', headers=self.headers, json={
            'amount': 20, 'payment_method': 'mpesa', 'reference_code': 'QWE111'})
        self.assertEqual(refused.status_code, 400, refused.get_json())
        # The database says it too: a second entry that is not voided cannot take the code.
        db.session.add(Transaction(tenant_id=self.tenant_id, farm_id=self.farm.id, customer_id=self.cira.id,
                                   transaction_type=TransactionType.PAYMENT, category=TransactionCategory.PAYMENT,
                                   amount=Decimal('20'), reference_code='QWE111', status='POSTED', timestamp=utc_now()))
        with self.assertRaises(IntegrityError):
            db.session.flush()
        db.session.rollback()
        self.assertEqual(self.balance(), Decimal('500.00'))

    def test_a_cancelled_payments_code_can_be_used_again(self):
        self.assertEqual(self.cancel(self.pay(300, reference='QWE333')).status_code, 200)
        self.pay(300, reference='QWE333')  # 201: the voided payment released the code
        self.assertEqual(Transaction.query.filter_by(reference_code='QWE333').count(), 2)
        self.assertEqual(self.balance(), Decimal('700.00'))

    def test_a_corrected_payment_is_not_corrected_or_cancelled_again(self):
        entry_id = self.pay(300)
        self.assertEqual(self.correct(entry_id, amount=30).status_code, 201)
        self.assertEqual((self.correct(entry_id, amount=40).status_code, self.cancel(entry_id).status_code), (422, 422))
        self.assertEqual(self.balance(), Decimal('970.00'))

    def test_another_farms_payment_is_not_found(self):
        other = make_tenant(name='Other Farm')
        make_farm(tenant=other, name='Other')
        stranger = make_customer(tenant=other, name='Stranger', phone_number='0712000177', account_balance=0)
        db.session.flush()
        entry = Transaction(tenant_id=other.id, customer_id=stranger.id, transaction_type=TransactionType.PAYMENT,
                            category=TransactionCategory.PAYMENT, amount=Decimal('50'), timestamp=utc_now())
        db.session.add(entry)
        db.session.commit()
        self.assertEqual((self.correct(entry.id, amount=5).status_code, self.cancel(entry.id).status_code), (404, 404))


class CancelTests(PaymentCorrectionTestCase):
    def test_cancelling_restores_the_balance_and_removes_it_from_income(self):
        entry_id = self.pay(300)
        self.assertEqual((self.balance(), self.income()), (Decimal('700.00'), (300.0, 300.0)))
        response = self.cancel(entry_id)
        body = response.get_json()
        self.assertEqual(response.status_code, 200, body)
        voided = body['voided_transaction']
        self.assertEqual((voided['status'], voided['void_reason'], voided['voided_by'], voided['replacement_transaction_id']),
                         ('VOIDED', 'Never paid', self.auth_user.id, None))
        self.assertEqual((body['customer']['account_balance'], self.balance()), (1000.0, Decimal('1000.00')))
        self.assertEqual(self.income(), (0.0, 0.0))
        self.assertEqual(Receipt.query.filter_by(transaction_id=entry_id).one().status, 'VOIDED')
        audit = TransactionAuditLog.query.filter_by(transaction_id=entry_id, action='VOIDED').one()
        self.assertEqual((audit.details['previous_balance'], audit.details['new_balance']), ('700.00', '1000.00'))
        self.assertEqual(Transaction.query.count(), 1)  # nothing deleted, nothing posted

    def test_refusals_change_nothing(self):
        entry_id = self.pay(300)
        income = Transaction(tenant_id=self.tenant_id, farm_id=self.farm.id, transaction_type=TransactionType.REVENUE,
                             category=TransactionCategory.OTHER_INCOME, amount=Decimal('80'), timestamp=utc_now())
        db.session.add(income)
        db.session.commit()
        for label, response, status in (
            ('no reason', self.cancel(entry_id, void_reason=''), 422),
            ('only a payment', self.cancel(income.id), 422),
            ('staff without ledger.correct', self.cancel(entry_id, headers=self.get_auth_headers(Role.FARM_HAND)), 403),
        ):
            with self.subTest(label):
                self.assertEqual(response.status_code, status, response.get_json())
        self.assertEqual((self.balance(), db.session.get(Transaction, entry_id).status), (Decimal('700.00'), 'POSTED'))
