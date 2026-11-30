"""The demo farm's milk, sales, deliveries, payments and receipts are internally consistent and
recorded the way the app records them today (charged sales, allocated payments)."""
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func

from app import db
from app.models.finance import (
    Buyer, BuyerAuditLog, Customer, Delivery, PaymentAllocation, PaymentStatus, Receipt, SalesLedger, Transaction,
    TransactionType,
)
from app.models.supply import MilkDisposition, MilkLog
from app.services.buyer_service import BuyerService
from app.services.demo_account import DemoAccount
from app.utils.clock import farm_today, to_farm_date
from tests.test_demo_account import DemoTestCase

CENT = Decimal('0.01')


class DemoAccountingTests(DemoTestCase):

    def setUp(self):
        super().setUp()
        self.t = self.demo_tenant.id
        self.buyers = {b.name: b for b in Buyer.query.filter_by(tenant_id=self.t)}

    def _allocated(self, column, key):
        return Decimal(db.session.query(func.coalesce(func.sum(PaymentAllocation.amount_applied), 0))
                       .filter(PaymentAllocation.tenant_id == self.t, column == key).scalar())

    def test_every_sale_is_charged_in_full_and_its_status_matches_what_was_paid(self):
        sales = SalesLedger.query.filter_by(tenant_id=self.t).all()
        self.assertTrue(sales)
        for sale in sales:
            charged = (Decimal(sale.liters_sold) * Decimal(sale.price_per_liter)).quantize(CENT)
            self.assertEqual(Decimal(sale.total_cost), charged, sale.id)
            self.assertEqual(Decimal(sale.total_amount), charged, sale.id)
            paid = self._allocated(PaymentAllocation.sales_ledger_id, sale.id)
            self.assertEqual(Decimal(sale.amount_paid), paid, sale.id)
            expected = (PaymentStatus.UNPAID if paid == 0 else
                        PaymentStatus.PAID if paid >= charged else PaymentStatus.PARTIALLY_PAID)
            self.assertEqual(sale.payment_status, expected, sale.id)

    def test_every_buyer_payment_is_fully_applied_receipted_and_audited(self):
        owner = DemoAccount.owner()
        payments = Transaction.query.filter(Transaction.tenant_id == self.t, Transaction.buyer_id.isnot(None),
                                            Transaction.transaction_type == TransactionType.PAYMENT).all()
        self.assertTrue(payments)
        for tx in payments:
            self.assertEqual(self._allocated(PaymentAllocation.transaction_id, tx.id), Decimal(tx.amount), tx.id)
            self.assertIsNotNone(Receipt.query.filter_by(transaction_id=tx.id).first(), tx.id)
            self.assertEqual(tx.posted_at, tx.timestamp)
            self.assertLessEqual(to_farm_date(tx.timestamp), farm_today(), tx.id)
        audits = BuyerAuditLog.query.filter_by(tenant_id=self.t, action='payment_received').all()
        self.assertEqual(len(audits), len(payments))
        self.assertTrue(all(a.performed_by == owner.id for a in audits))

    def test_buyer_balances_are_what_was_charged_minus_what_was_paid(self):
        listed = {b['name']: b for b in self.client.get('/api/finance/buyers', headers=self.demo_headers()).get_json()}
        for name, buyer in self.buyers.items():
            charged = sum(Decimal(s.total_cost) for s in SalesLedger.query.filter_by(tenant_id=self.t, buyer_id=buyer.id))
            paid = sum(Decimal(tx.amount) for tx in Transaction.query.filter_by(
                tenant_id=self.t, buyer_id=buyer.id, transaction_type=TransactionType.PAYMENT))
            self.assertEqual(Decimal(str(BuyerService.get_buyer_balance(buyer.id, self.t))).quantize(CENT),
                             (charged - paid).quantize(CENT), name)
            self.assertAlmostEqual(listed[name]['current_balance'], float(charged - paid), places=2)
            self.assertGreater(charged - paid, 0, name)

    def test_payment_pattern(self):
        today = farm_today()
        coop = self.buyers['Kaptembwo Dairy Cooperative']
        for sale in SalesLedger.query.filter_by(tenant_id=self.t, buyer_id=coop.id):
            this_month = (sale.date.year, sale.date.month) == (today.year, today.month)
            self.assertEqual(sale.payment_status, PaymentStatus.UNPAID if this_month else PaymentStatus.PAID, sale.date)
        hotel = self.buyers['Menengai Hills Hotel']
        statuses = [s.payment_status for s in SalesLedger.query.filter_by(tenant_id=self.t, buyer_id=hotel.id)]
        self.assertEqual(statuses.count(PaymentStatus.PARTIALLY_PAID), 1)
        self.assertIn(PaymentStatus.PAID, statuses)
        self.assertIn(PaymentStatus.UNPAID, statuses)

    def test_customer_balances_are_deliveries_minus_payments(self):
        for customer in Customer.query.filter_by(tenant_id=self.t):
            delivered = sum(Decimal(d.total_price) for d in Delivery.query.filter_by(tenant_id=self.t, customer_id=customer.id))
            paid = sum(Decimal(tx.amount) for tx in Transaction.query.filter_by(
                tenant_id=self.t, customer_id=customer.id, transaction_type=TransactionType.PAYMENT))
            self.assertEqual(Decimal(customer.account_balance), delivered - paid, customer.name)

    def test_every_payment_has_a_receipt(self):
        payments = Transaction.query.filter_by(tenant_id=self.t, transaction_type=TransactionType.PAYMENT).all()
        receipted = {r.transaction_id for r in Receipt.query.filter_by(tenant_id=self.t)}
        self.assertEqual([tx.id for tx in payments if tx.id not in receipted], [])

    def test_no_day_uses_more_milk_than_was_saleable(self):
        saleable = defaultdict(Decimal)
        for log in MilkLog.query.filter_by(tenant_id=self.t, is_saleable=True):
            saleable[to_farm_date(log.timestamp)] += Decimal(str(log.amount_liters))
        used = defaultdict(Decimal)
        for sale in SalesLedger.query.filter_by(tenant_id=self.t):
            used[sale.date] += Decimal(sale.liters_sold)
        for delivery in Delivery.query.filter_by(tenant_id=self.t):
            used[delivery.date] += Decimal(delivery.liters_delivered)
        for disposition in MilkDisposition.query.filter_by(tenant_id=self.t):
            used[disposition.disposition_date] += Decimal(disposition.liters)
        over = {day: (used[day], saleable[day]) for day in used if used[day] > saleable[day] + CENT}
        self.assertEqual(over, {})
