"""app/services/subscription_payments.py: the one path by which a payment extends a subscription."""
from datetime import timedelta
from decimal import Decimal

import time_machine
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.audit import AuditLog
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.services import subscription_service
from app.services.subscription_payments import PaymentRefused, record_payment
from app.utils.clock import farm_day_bounds, farm_today, utc_now
from tests.base import BaseTestCase
from tests.factories import make_cow, make_tenant

ACTOR = {'source': 'test'}


class RecordPaymentTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)
        # Created before the launch: the derived 30-day trial (+30 founding bonus).
        self.tenant.created_at = self.tenant.created_at - timedelta(days=2)
        db.session.commit()

    def _pay(self, reference='RCPT0001', *, amount=1500, months=1, at=None, **kwargs):
        return record_payment(self.tenant, amount_kes=amount, months=months, reference=reference,
                              effective_at=at or utc_now(), user_id=None, actor=ACTOR, **kwargs)

    def _period_end(self):
        return subscription_service.compute_state(self.tenant).timeline.period_last_day

    def test_writes_the_entry_and_its_audit_without_committing(self):
        entry = self._pay(amount=1600)
        self.assertEqual((entry.kind, entry.amount_kes, entry.quoted_amount_kes, entry.tier),
                         (LedgerKind.PAYMENT, Decimal('1600'), Decimal('1500'), 'SMALL'))
        audit = AuditLog.query.filter_by(action='SUBSCRIPTION_PAYMENT_RECORDED').one()
        self.assertIn("'source': 'test'", audit.new_value)
        db.session.rollback()
        self.assertEqual(SubscriptionLedgerEntry.query.count(), 0)

    def test_a_reference_credits_once_across_farms(self):
        self._pay()
        db.session.commit()
        other = make_tenant(name='Other')
        with self.assertRaises(PaymentRefused) as refused:
            record_payment(other, amount_kes=1500, months=1, reference='RCPT0001', effective_at=utc_now(),
                           user_id=None, actor=ACTOR)
        self.assertEqual(refused.exception.reason, 'DUPLICATE_REFERENCE')

    def test_the_database_refuses_a_duplicate_payment_reference(self):
        self._pay()
        db.session.commit()
        db.session.add(SubscriptionLedgerEntry(tenant_id=self.tenant.id, kind=LedgerKind.PAYMENT, months=1,
                                               amount_kes=1, reference='RCPT0001'))
        with self.assertRaises(IntegrityError):
            db.session.flush()
        db.session.rollback()

    def test_below_the_quote_is_refused(self):
        with self.assertRaises(PaymentRefused) as refused:
            self._pay(amount=1499)
        self.assertEqual(refused.exception.reason, 'BELOW_QUOTE')
        self.assertEqual(SubscriptionLedgerEntry.query.count(), 0)

    def test_a_frozen_quote_is_kept_when_the_herd_grows(self):
        frozen = subscription_service.quote(self.tenant, 1)
        for n in range(12):
            make_cow(tenant=self.tenant, tag_number=f'C-{n}')
        db.session.commit()
        entry = self._pay(quote=frozen)
        self.assertEqual((entry.tier, entry.quoted_amount_kes, entry.active_cows), ('SMALL', Decimal('1500'), 0))

    def test_paying_before_the_period_ends_extends_from_its_end(self):
        end = self._period_end()
        self._pay()
        state = subscription_service.compute_state(self.tenant)
        self.assertEqual(state.timeline.segments[-1][0], end + timedelta(days=1))
        self.assertGreater(state.timeline.period_last_day, end + timedelta(days=27))

    def test_paying_in_grace_extends_from_the_period_end(self):
        end = self._period_end()
        with time_machine.travel(farm_day_bounds(end + timedelta(days=3))[0] + timedelta(hours=8), tick=False):
            self.assertEqual(subscription_service.compute_state(self.tenant).status, 'GRACE')
            self._pay()
            state = subscription_service.compute_state(self.tenant)
        self.assertEqual(state.timeline.segments[-1][0], end + timedelta(days=1))
        self.assertEqual(state.status, 'ACTIVE')

    def test_paying_when_read_only_extends_from_the_payment_day(self):
        end = self._period_end()
        pay_day = end + timedelta(days=40)
        with time_machine.travel(farm_day_bounds(pay_day)[0] + timedelta(hours=8), tick=False):
            self.assertEqual(subscription_service.compute_state(self.tenant).status, 'READ_ONLY')
            self._pay()
            state = subscription_service.compute_state(self.tenant)
        self.assertEqual(state.timeline.segments[-1][0], pay_day)
        self.assertEqual(state.status, 'ACTIVE')
