"""What a receipt freezes at issue: the farm's receipt phone (set in the farm settings) and the
balance the payment leaves, issued in the same database transaction as the payment itself."""
from datetime import date
from decimal import Decimal
from unittest import mock

from app import db
from app.models.finance import Receipt, SalesLedger, Transaction
from app.models.user import Role
from app.services.buyer_service import BuyerService
from app.services.payment_service import PaymentService
from app.services.receipt_service import ReceiptService
from tests.base import BaseTestCase
from tests.factories import make_buyer, make_customer


class FarmReceiptPhoneSettingTestCase(BaseTestCase):

    def test_empty_by_default_set_normalised_and_cleared(self):
        headers = self.get_auth_headers(Role.FARMER)
        self.assertIsNone(self.client.get('/api/farm/settings', headers=headers).get_json()['receipt_phone'])
        saved = self.client.patch('/api/farm/settings', headers=headers, json={'receipt_phone': '0712 345 678'})
        self.assertEqual((saved.status_code, saved.get_json()['receipt_phone']), (200, '+254712345678'))
        cleared = self.client.patch('/api/farm/settings', headers=headers, json={'receipt_phone': ''})
        self.assertIsNone(cleared.get_json()['receipt_phone'])

    def test_a_bad_number_is_refused_with_a_field_reason(self):
        headers = self.get_auth_headers(Role.FARMER)
        for value in ('call me', '12', 712345678):
            response = self.client.patch('/api/farm/settings', headers=headers, json={'receipt_phone': value})
            body = response.get_json()
            self.assertEqual((response.status_code, body['code'], body['fields']),
                             (400, 'VALIDATION_ERROR', {'receipt_phone': 'invalid'}), value)

    def test_only_farm_administrators_set_it(self):
        headers = self.get_auth_headers(Role.FARM_MANAGER)
        refused = self.client.patch('/api/farm/settings', headers=headers, json={'receipt_phone': '0712345678'})
        self.assertEqual(refused.status_code, 403)
        self.assertIsNone(db.session.get(type(self.farm), self.farm.id).receipt_phone)


class ReceiptSnapshotTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)

    def _buyer_with_debt(self, owed=1000):
        buyer = make_buyer(tenant=self.tenant)
        db.session.add(SalesLedger(tenant_id=self.tenant.id, buyer_id=buyer.id, date=date(2026, 11, 20),
                                   liters_sold=20, price_per_liter=50, total_amount=owed, total_cost=owed,
                                   amount_paid=0, payment_status='UNPAID'))
        db.session.commit()
        return buyer

    def _receipt(self, transaction_id):
        return Receipt.query.filter_by(transaction_id=transaction_id).one()

    def test_phone_is_shown_only_when_the_owner_set_it_and_is_frozen_at_issue(self):
        customer = make_customer(tenant=self.tenant, account_balance=Decimal('500'))
        db.session.commit()
        _, first = PaymentService.record_customer_payment(
            tenant_id=self.tenant_id, customer_id=customer.id, amount=100, reference_code='QK1')
        # Nobody chose a receipt phone: none is printed, not the user's own.
        self.assertIsNone(self._receipt(first.id).snapshot['farm']['receipt_phone'])

        self.client.patch('/api/farm/settings', headers=self.headers, json={'receipt_phone': '0712345678'})
        _, second = PaymentService.record_customer_payment(
            tenant_id=self.tenant_id, customer_id=customer.id, amount=100, reference_code='QK2')
        self.assertEqual(self._receipt(second.id).snapshot['farm']['receipt_phone'], '+254712345678')

        self.client.patch('/api/farm/settings', headers=self.headers, json={'receipt_phone': '0722000000'})
        self.assertEqual(self._receipt(second.id).snapshot['farm']['receipt_phone'], '+254712345678')

    def test_buyer_payment_freezes_the_balance_it_leaves(self):
        buyer = self._buyer_with_debt(1000)
        response = self.client.post(f'/api/finance/buyers/{buyer.id}/payments', headers=self.headers,
                                    json={'amount': 400, 'reference_code': 'QK3'})
        self.assertEqual(response.status_code, 201, response.get_json())
        transaction = Transaction.query.filter_by(buyer_id=buyer.id).one()
        snapshot = self._receipt(transaction.id).snapshot
        self.assertEqual(snapshot['balance_after'], 600.0)
        # No note typed: the generated "Payment from buyer #…" is not the farmer's note.
        self.assertTrue(transaction.description.startswith('Payment from buyer'))
        self.assertIsNone(snapshot['note'])

        # Later payments change the live balance, never an issued receipt's.
        self.client.post(f'/api/finance/buyers/{buyer.id}/payments', headers=self.headers,
                         json={'amount': 600, 'reference_code': 'QK4', 'note': 'November milk'})
        self.assertEqual(BuyerService.get_buyer_balance(buyer.id, self.tenant_id), 0)
        self.assertEqual(self._receipt(transaction.id).snapshot['balance_after'], 600.0)
        last = Transaction.query.filter_by(buyer_id=buyer.id, reference_code='QK4').one()
        self.assertEqual((self._receipt(last.id).snapshot['balance_after'], self._receipt(last.id).snapshot['note']),
                         (0.0, 'November milk'))

    def test_customer_payment_freezes_the_balance_including_zero_and_credit(self):
        customer = make_customer(tenant=self.tenant, account_balance=Decimal('300'))
        db.session.commit()
        for amount, reference, expected in ((300, 'QK5', 0.0), (50, 'QK6', -50.0)):
            response = self.client.post(f'/api/finance/customers/{customer.id}/payments', headers=self.headers,
                                        json={'amount': amount, 'reference_code': reference})
            self.assertEqual(response.status_code, 201, response.get_json())
            transaction = Transaction.query.filter_by(reference_code=reference).one()
            self.assertEqual(self._receipt(transaction.id).snapshot['balance_after'], expected)
            self.assertIsNone(self._receipt(transaction.id).snapshot['note'])

    def test_a_revenue_entry_stores_no_balance_and_keeps_its_own_description(self):
        response = self.client.post('/api/finance/ledger', headers=self.headers, json={
            'transaction_type': 'Revenue', 'category': 'Milk Sale', 'amount': 250,
            'income_source': 'Gate sale', 'payment_method': 'Cash', 'description': 'Two crates'})
        self.assertEqual(response.status_code, 201, response.get_json())
        snapshot = self._receipt(response.get_json()['id']).snapshot
        self.assertIsNone(snapshot['balance_after'])
        self.assertEqual(snapshot['note'], 'Two crates')


class ReceiptIssuedWithPaymentTestCase(BaseTestCase):
    """A failure leaves neither a payment without a receipt nor a receipt without a payment."""

    def _buyer_with_debt(self):
        buyer = make_buyer(tenant=self.tenant)
        sale = SalesLedger(tenant_id=self.tenant.id, buyer_id=buyer.id, date=date(2026, 11, 20), liters_sold=20,
                           price_per_liter=50, total_amount=1000, total_cost=1000, amount_paid=0,
                           payment_status='UNPAID')
        db.session.add(sale)
        db.session.commit()
        return buyer.id, sale.id

    def _assert_nothing_recorded(self):
        self.assertEqual((Transaction.query.count(), Receipt.query.count()), (0, 0))

    def test_buyer_payment_is_undone_when_the_receipt_fails(self):
        buyer_id, sale_id = self._buyer_with_debt()
        with mock.patch.object(ReceiptService, 'issue', side_effect=RuntimeError('render failed')):
            with self.assertRaises(RuntimeError):
                BuyerService.allocate_payment(buyer_id=buyer_id, tenant_id=self.tenant_id, amount=400,
                                              reference_code='QK7')
        self._assert_nothing_recorded()
        self.assertEqual(float(db.session.get(SalesLedger, sale_id).amount_paid or 0), 0.0)
        self.assertEqual(BuyerService.get_buyer_balance(buyer_id, self.tenant_id), 1000)

    def test_no_receipt_is_kept_when_the_buyer_payment_fails(self):
        buyer_id, _ = self._buyer_with_debt()
        with mock.patch.object(BuyerService, 'apply_payment_to_sales', side_effect=RuntimeError('allocation failed')):
            with self.assertRaises(RuntimeError):
                BuyerService.allocate_payment(buyer_id=buyer_id, tenant_id=self.tenant_id, amount=400,
                                              reference_code='QK8')
        self._assert_nothing_recorded()

    def test_customer_payment_is_undone_when_the_receipt_fails(self):
        customer = make_customer(tenant=self.tenant, account_balance=Decimal('500'))
        db.session.commit()
        customer_id = customer.id
        with mock.patch.object(ReceiptService, 'issue', side_effect=RuntimeError('render failed')):
            with self.assertRaises(RuntimeError):
                PaymentService.record_customer_payment(tenant_id=self.tenant_id, customer_id=customer_id,
                                                       amount=100, reference_code='QK9')
        self._assert_nothing_recorded()
        self.assertEqual(db.session.get(type(customer), customer_id).account_balance, Decimal('500'))
