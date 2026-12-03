"""GET /api/subscription/payments/<id> and flask subscription reconcile: stuck payments are settled
by the server's own STK query (every Daraja call mocked)."""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from app import db
from app.models.subscription import (
    LedgerKind, PaymentStatus, SubscriptionLedgerEntry, SubscriptionPaymentRequest, UnmatchedMpesaPayment,
)
from app.services.daraja_client import QueryOutcome
from app.utils.clock import utc_now
from tests.factories import make_tenant
from tests.payment_helpers import PaymentTestCase, mock_query, query_result

_counter = iter(range(1, 10_000))


def make_request(tenant, *, minutes_ago, status=PaymentStatus.PENDING, **fields):
    number = next(_counter)
    request = SubscriptionPaymentRequest(
        tenant_id=tenant.id, plan='MONTHLY', months=1, amount_kes=Decimal('1500'), tier='SMALL', active_cows=0,
        price_table_date=date(2026, 1, 1), phone_masked='+254*****678',
        phone_hash='h' * 64, account_reference=tenant.farm_code, status=status,
        checkout_request_id=f'ws_CO_{number}', created_at=utc_now() - timedelta(minutes=minutes_ago), **fields)
    db.session.add(request)
    db.session.commit()
    return request


class PaymentStatusEndpointTestCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.owner_headers(key=None)

    def get(self, request):
        return self.client.get(f'/api/subscription/payments/{request.id}', headers=self.headers)

    def test_a_young_pending_payment_is_not_queried(self):
        request = make_request(self.tenant, minutes_ago=1)
        with mock_query() as query:
            body = self.get(request).get_json()
        self.assertEqual(body['payment']['status'], 'PENDING')
        query.assert_not_called()

    def test_a_timed_out_payment_is_settled_by_the_query(self):
        request = make_request(self.tenant, minutes_ago=5)
        with mock_query() as query:
            response = self.get(request)
        self.assertEqual((response.status_code, response.get_json()['payment']['status']), (200, 'PAID'))
        self.assertEqual(query.call_count, 1)
        entry = SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).one()
        db.session.refresh(request)
        # Settled by query: counts from the request's start, referenced by the checkout id.
        self.assertEqual((entry.effective_at, entry.reference), (request.created_at, request.checkout_request_id))

    def test_at_most_one_query_per_30_seconds(self):
        request = make_request(self.tenant, minutes_ago=5)
        with mock_query(return_value=query_result(QueryOutcome.PENDING)) as query:
            self.get(request)
            self.get(request)
        self.assertEqual(query.call_count, 1)
        request = db.session.get(SubscriptionPaymentRequest, request.id)
        request.last_queried_at = utc_now() - timedelta(seconds=31)
        db.session.commit()
        with mock_query(return_value=query_result(QueryOutcome.PENDING)) as query:
            self.assertEqual(self.get(request).get_json()['payment']['status'], 'PENDING')
        self.assertEqual(query.call_count, 1)

    def test_another_farms_payment_is_not_found(self):
        other = make_request(make_tenant(name='Other'), minutes_ago=5)
        with mock_query() as query:
            response = self.get(other)
        self.assertEqual((response.status_code, response.get_json()['code']), (404, 'NOT_FOUND'))
        query.assert_not_called()


class ReconcileTestCase(PaymentTestCase):

    def _cli(self, *args, input=None):
        result = self.app.test_cli_runner().invoke(args=['subscription', *args], input=input)
        db.session.expire_all()
        return result

    def _statuses(self):
        return {request.id: request.status for request in SubscriptionPaymentRequest.query}

    def test_dry_run_queries_and_changes_nothing(self):
        make_request(self.tenant, minutes_ago=5)
        with mock_query() as query:
            result = self._cli('reconcile', '--dry-run')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('pending: 1 (1 due a query, 0 past 24 hours)', result.output)
        query.assert_not_called()
        self.assertEqual(set(self._statuses().values()), {PaymentStatus.PENDING})

    def test_settles_stuck_payments_and_expires_after_24_hours(self):
        other = make_tenant(name='Other')
        young = make_request(self.tenant, minutes_ago=1)
        paid = make_request(other, minutes_ago=5)
        stale = make_request(make_tenant(name='Third'), minutes_ago=25 * 60)
        answers = {paid.checkout_request_id: query_result(),
                   stale.checkout_request_id: query_result(QueryOutcome.PENDING)}
        with mock_query(side_effect=lambda credentials, checkout_id, **kw: answers[checkout_id]) as query:
            result = self._cli('reconcile')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(query.call_count, 2)
        self.assertEqual(self._statuses(), {young.id: PaymentStatus.PENDING, paid.id: PaymentStatus.PAID,
                                            stale.id: PaymentStatus.EXPIRED})
        self.assertIn('queried: 2 -> EXPIRED 1, PAID 1; errors: 0', result.output)
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).one().tenant_id, other.id)

    def test_lists_amount_mismatches_by_farm_code_without_phones(self):
        make_request(self.tenant, minutes_ago=60, status=PaymentStatus.AMOUNT_MISMATCH,
                     paid_amount_kes=Decimal('1'), mpesa_receipt='TLC1ABCD2E')
        result = self._cli('reconcile')
        self.assertIn(f'amount mismatches to settle by hand: 1 ({self.tenant.farm_code})', result.output)
        status = self._cli('status', '--farm', str(self.tenant_id))
        self.assertIn('Amount mismatches to settle by hand (1):', status.output)
        self.assertIn('asked KES 1,500, paid KES 1 ref TLC1ABCD2E', status.output)
        for output in (result.output, status.output):
            self.assertNotIn('712345678', output)
            self.assertNotIn('+254', output)

    def test_refuses_without_mpesa_configuration(self):
        make_request(self.tenant, minutes_ago=5)
        self.app.config['SUBSCRIPTION_MPESA_CONSUMER_KEY'] = None
        with mock_query() as query:
            result = self._cli('reconcile')
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn('not configured', result.output)
        query.assert_not_called()

    def test_one_failure_does_not_stop_the_run(self):
        first = make_request(self.tenant, minutes_ago=5)
        second = make_request(make_tenant(name='Other'), minutes_ago=5)
        with patch('app.services.subscription_settlement.query',
                   side_effect=[RuntimeError('boom'), second]) as query:
            result = self._cli('reconcile')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(query.call_count, 2)
        self.assertIn('errors: 1', result.output)
        self.assertEqual(self._statuses()[first.id], PaymentStatus.PENDING)

    def test_lists_unmatched_payments_by_receipt_until_settled_by_hand(self):
        for receipt in ('TLC1UNMAT1', 'TLC1UNMAT2'):
            db.session.add(UnmatchedMpesaPayment(mpesa_receipt=receipt, amount_kes=Decimal('1500'),
                                                 phone_masked='+254*****678'))
        db.session.commit()
        result = self._cli('reconcile')
        self.assertIn('unmatched M-Pesa payments to settle by hand: 2 (TLC1UNMAT1, TLC1UNMAT2)', result.output)
        status = self._cli('status', '--farm', str(self.tenant_id))
        self.assertIn('Any farm: unmatched M-Pesa payments to settle by hand: 2', status.output)
        for output in (result.output, status.output):
            self.assertNotIn('+254', output)

        # Recorded by hand against the right farm: no longer listed.
        recorded = self._cli('record-payment', '--farm', str(self.tenant_id), '--amount', '1500', '--months', '1',
                             '--reference', 'TLC1UNMAT1', input='y\n')
        self.assertEqual(recorded.exit_code, 0, recorded.output)
        self.assertIn('settle by hand: 1 (TLC1UNMAT2)', self._cli('reconcile').output)
