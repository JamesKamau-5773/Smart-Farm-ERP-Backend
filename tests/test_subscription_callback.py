"""POST /api/subscription/mpesa/callback/<token>: Safaricom's answer, confirmed by the server's own
STK query before anything is credited (every Daraja call mocked)."""
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app import db
from app.models.audit import AuditLog
from app.models.subscription import (
    LedgerKind, PaymentStatus, SubscriptionLedgerEntry, SubscriptionPaymentRequest, UnmatchedMpesaPayment,
)
from app.services import subscription_service, subscription_settlement
from app.services.daraja_client import DarajaUnavailable, QueryOutcome
from tests.payment_helpers import CALLBACK_TOKEN, PaymentTestCase, mock_push, mock_query, query_result

# A minute ago, to the second. Daraja's TransactionDate is Nairobi time (UTC+3, no DST); stored in UTC.
TRANSACTION_AT = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(microsecond=0)
TRANSACTION_DATE = int((TRANSACTION_AT + timedelta(hours=3)).strftime('%Y%m%d%H%M%S'))
ACK = {'ResultCode': 0, 'ResultDesc': 'Accepted'}
SETTINGS = {'milking_sessions': ['Morning', 'Evening']}


def success_body(checkout_id='ws_CO_0001', amount=1500, receipt='TLC1ABCD2E'):
    return {'Body': {'stkCallback': {
        'MerchantRequestID': 'm-1', 'CheckoutRequestID': checkout_id, 'ResultCode': 0,
        'ResultDesc': 'The service request is processed successfully.',
        'CallbackMetadata': {'Item': [
            {'Name': 'Amount', 'Value': amount}, {'Name': 'MpesaReceiptNumber', 'Value': receipt},
            {'Name': 'TransactionDate', 'Value': TRANSACTION_DATE}, {'Name': 'PhoneNumber', 'Value': 254712345678},
        ]},
    }}}


def failure_body(checkout_id='ws_CO_0001', code=1032):
    return {'Body': {'stkCallback': {'MerchantRequestID': 'm-1', 'CheckoutRequestID': checkout_id,
                                     'ResultCode': code, 'ResultDesc': 'Request cancelled by user'}}}


class CallbackTestCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.owner_headers()
        self.payer_id = self.auth_user.id
        with mock_push():
            self.payment_id = self.start(self.headers).get_json()['payment']['id']

    def callback(self, body, token=CALLBACK_TOKEN, **kwargs):
        return self.client.post(f'/api/subscription/mpesa/callback/{token}', json=body, **kwargs)

    def payment(self):
        db.session.expire_all()
        return db.session.get(SubscriptionPaymentRequest, self.payment_id)

    def payments(self):
        return SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).all()

    def test_a_confirmed_payment_extends_the_period_from_its_end(self):
        period_end = subscription_service.compute_state(self.tenant).timeline.period_last_day
        with mock_query() as query:
            response = self.callback(success_body())
        self.assertEqual((response.status_code, response.get_json()), (200, ACK))
        self.assertEqual(query.call_args.args[1], 'ws_CO_0001')
        payment = self.payment()
        self.assertEqual((payment.status, payment.mpesa_receipt), (PaymentStatus.PAID, 'TLC1ABCD2E'))
        [entry] = self.payments()
        self.assertEqual((entry.id, entry.reference, entry.amount_kes, entry.months),
                         (payment.ledger_entry_id, 'TLC1ABCD2E', Decimal('1500'), 1))
        # The callback's TransactionDate is Nairobi time; stored in UTC.
        self.assertEqual(entry.effective_at, TRANSACTION_AT)
        state = subscription_service.compute_state(self.tenant)
        self.assertEqual(state.timeline.segments[-1][0], period_end + timedelta(days=1))
        audit = AuditLog.query.filter_by(action='SUBSCRIPTION_PAYMENT_RECORDED').one()
        self.assertEqual(audit.user_id, self.payer_id)
        self.assertIn("'source': 'mpesa_stk'", audit.new_value)

    def test_a_duplicate_callback_adds_nothing(self):
        with mock_query():
            self.callback(success_body())
        period_end = subscription_service.compute_state(self.tenant).timeline.period_last_day
        with mock_query() as query:
            self.assertEqual(self.callback(success_body()).get_json(), ACK)
        query.assert_not_called()
        self.assertEqual(len(self.payments()), 1)
        self.assertEqual(subscription_service.compute_state(self.tenant).timeline.period_last_day, period_end)

    def test_a_wrong_token_changes_nothing(self):
        with mock_query() as query:
            response = self.callback(success_body(), token='wrong-token')
        self.assertEqual((response.status_code, response.get_json()['code']), (404, 'NOT_FOUND'))
        query.assert_not_called()
        self.assertEqual(self.payment().status, PaymentStatus.PENDING)
        self.assertEqual(self.payment().mpesa_receipt, None)

    def test_an_unmatched_success_is_stored_once_and_never_credited(self):
        period_end = subscription_service.compute_state(self.tenant).timeline.period_last_day
        with mock_query() as query:
            for _ in range(2):   # Safaricom may send it twice
                self.assertEqual(self.callback(success_body(checkout_id='ws_CO_unknown')).get_json(), ACK)
        query.assert_not_called()
        self.assertEqual(self.payments(), [])
        self.assertEqual(self.payment().status, PaymentStatus.PENDING)
        self.assertEqual(subscription_service.compute_state(self.tenant).timeline.period_last_day, period_end)
        [unmatched] = UnmatchedMpesaPayment.query.all()
        self.assertEqual((unmatched.mpesa_receipt, unmatched.amount_kes, unmatched.phone_masked,
                          unmatched.transaction_at, unmatched.checkout_request_id),
                         ('TLC1ABCD2E', Decimal('1500'), '+254*****678', TRANSACTION_AT, 'ws_CO_unknown'))
        stored = ' '.join(str(value) for value in vars(unmatched).values())
        self.assertNotIn('712345678', stored)

    def test_an_unmatched_failure_is_not_stored(self):
        with mock_query() as query:
            self.assertEqual(self.callback(failure_body(checkout_id='ws_CO_unknown')).get_json(), ACK)
        query.assert_not_called()
        self.assertEqual(UnmatchedMpesaPayment.query.count(), 0)

    def test_an_unreadable_callback_is_acknowledged(self):
        with mock_query() as query:
            self.assertEqual(self.callback({'hello': 'world'}).get_json(), ACK)
        query.assert_not_called()

    def test_a_failed_query_leaves_it_pending_with_what_the_callback_said(self):
        for side_effect, result in ((DarajaUnavailable('down'), None), (None, query_result(QueryOutcome.PENDING))):
            with mock_query(side_effect=side_effect, return_value=result):
                self.assertEqual(self.callback(success_body()).get_json(), ACK)
            self.assertEqual(self.payment().status, PaymentStatus.PENDING)
        self.assertEqual(self.payments(), [])
        # A later query confirms it with the callback's receipt and transaction time.
        with mock_query():
            subscription_settlement.query(self.payment())
        [entry] = self.payments()
        self.assertEqual((entry.reference, entry.effective_at), ('TLC1ABCD2E', TRANSACTION_AT))

    def test_an_amount_mismatch_adds_no_time_and_is_audited(self):
        period_end = subscription_service.compute_state(self.tenant).timeline.period_last_day
        with mock_query():
            self.callback(success_body(amount=1))
        payment = self.payment()
        self.assertEqual((payment.status, payment.paid_amount_kes), (PaymentStatus.AMOUNT_MISMATCH, Decimal('1')))
        self.assertEqual(self.payments(), [])
        self.assertEqual(subscription_service.compute_state(self.tenant).timeline.period_last_day, period_end)
        audit = AuditLog.query.filter_by(action='SUBSCRIPTION_PAYMENT_AMOUNT_MISMATCH').one()
        self.assertEqual(audit.user_id, self.payer_id)

    def test_a_failure_confirmed_by_the_query(self):
        with mock_query(return_value=query_result(QueryOutcome.FAILED, '1032')):
            self.callback(failure_body())
        self.assertEqual((self.payment().status, self.payment().result_code), (PaymentStatus.FAILED, '1032'))
        self.assertEqual(self.payments(), [])

    def test_a_failure_callback_contradicted_by_the_query_is_credited(self):
        with mock_query():
            self.callback(failure_body())
        payment = self.payment()
        self.assertEqual(payment.status, PaymentStatus.PAID)
        # Settled by query: counts from the request's start, referenced by the checkout id.
        [entry] = self.payments()
        self.assertEqual((entry.reference, entry.effective_at), ('ws_CO_0001', payment.created_at))

    def test_the_optional_ip_allowlist(self):
        self.app.config['SUBSCRIPTION_MPESA_CALLBACK_ALLOWED_IPS'] = ('196.201.214.200',)
        with mock_query() as query:
            refused = self.callback(success_body(), environ_base={'REMOTE_ADDR': '10.0.0.9'})
            allowed = self.callback(success_body(), environ_base={'REMOTE_ADDR': '196.201.214.200'})
        self.assertEqual((refused.status_code, allowed.status_code), (404, 200))
        self.assertEqual(query.call_count, 1)

    def test_logs_carry_no_phone_token_or_body(self):
        with self.assertLogs(level=logging.DEBUG) as captured, mock_query():
            logging.getLogger('app').info('marker')
            self.callback(success_body())
        text = '\n'.join(captured.output) + ''.join(str(getattr(record, '__dict__', '')) for record in captured.records)
        for secret in ('712345678', CALLBACK_TOKEN, 'TransactionDate'):
            self.assertNotIn(secret, text)


class ReadOnlyFarmPaysTestCase(PaymentTestCase):

    def test_a_read_only_farm_pays_and_becomes_writable(self):
        self.make_read_only()
        headers = self.owner_headers(key=None)
        self.assertEqual(self.client.patch('/api/farm/settings', json=SETTINGS, headers=headers).status_code, 402)
        with mock_push():
            self.assertEqual(self.start({**headers, 'Idempotency-Key': 'pay-1'}).status_code, 202)
        with mock_query():
            self.client.post(f'/api/subscription/mpesa/callback/{CALLBACK_TOKEN}', json=success_body())
        response = self.client.patch('/api/farm/settings', json=SETTINGS, headers=headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(subscription_service.compute_state(self.tenant).status, 'ACTIVE')
