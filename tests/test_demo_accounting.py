"""The demo farm's milk, sales, deliveries, payments and receipts are internally consistent and
recorded the way the app records them today (charged sales, allocated payments)."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

import time_machine
from sqlalchemy import func

from app import db
from app.models.finance import (
    Buyer, BuyerAuditLog, Customer, Delivery, PaymentAllocation, PaymentStatus, Receipt, SalesLedger, Transaction,
    TransactionType,
)
from app.models.supply import MilkDisposition, MilkLog
from app.services.buyer_service import BuyerService
from app.services.demo_account import DemoAccount
from app.services.demo_seed_service import DemoSeedService
from app.utils.clock import farm_timezone, farm_today, to_farm_date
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

    # Farm wall-clock moments (FARM_TIMEZONE) -> hotel sales expected in that ISO week. The hotel buys on
    # Wednesdays and Saturdays, so on a Monday its open week has no sales yet. 01:30 on the farm is still
    # the previous day in UTC, so "this week" must come from the farm day.
    PAYMENT_PATTERN_DAYS = {
        'Monday, no hotel sale yet this week': (datetime(2026, 11, 30, 1, 30), 0),
        'Wednesday, a hotel sale today': (datetime(2026, 12, 2, 1, 30), 1),
    }

    def test_payment_pattern(self):
        for label, (wall_clock, hotel_sales_this_week) in self.PAYMENT_PATTERN_DAYS.items():
            moment = wall_clock.replace(tzinfo=farm_timezone())
            with self.subTest(label), time_machine.travel(moment, tick=False):
                DemoSeedService.seed()
                self.assertEqual(farm_today(), wall_clock.date())
                self._assert_payment_pattern(farm_today(), hotel_sales_this_week)

    def _assert_payment_pattern(self, today, hotel_sales_this_week):
        """The cooperative owes only this month; the hotel owes only this ISO week, and its latest weekly
        payment left exactly one earlier sale part-paid."""
        tenant_id = DemoAccount.tenant().id  # the seed above rebuilt the demo workspace
        buyers = {b.name: b for b in Buyer.query.filter_by(tenant_id=tenant_id)}
        coop = buyers['Kaptembwo Dairy Cooperative']
        for sale in SalesLedger.query.filter_by(tenant_id=tenant_id, buyer_id=coop.id):
            this_month = (sale.date.year, sale.date.month) == (today.year, today.month)
            self.assertEqual(sale.payment_status, PaymentStatus.UNPAID if this_month else PaymentStatus.PAID, sale.date)

        hotel = buyers['Menengai Hills Hotel']
        this_week = tuple(today.isocalendar()[:2])
        open_sales, earlier = [], []
        for sale in SalesLedger.query.filter_by(tenant_id=tenant_id, buyer_id=hotel.id):
            (open_sales if tuple(sale.date.isocalendar()[:2]) == this_week else earlier).append(sale)
        self.assertEqual(len(open_sales), hotel_sales_this_week)
        for sale in open_sales:
            self.assertEqual(sale.payment_status, PaymentStatus.UNPAID, sale.date)
        statuses = [sale.payment_status for sale in earlier]
        self.assertEqual(statuses.count(PaymentStatus.PARTIALLY_PAID), 1)
        self.assertIn(PaymentStatus.PAID, statuses)
        self.assertNotIn(PaymentStatus.UNPAID, statuses)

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
