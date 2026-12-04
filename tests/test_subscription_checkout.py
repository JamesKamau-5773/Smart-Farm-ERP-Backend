"""POST /api/subscription/payments: starting an M-Pesa payment (every Daraja call mocked)."""
from datetime import timedelta
from decimal import Decimal

from app import db
from app.models.subscription import PaymentStatus, SubscriptionPaymentRequest
from app.models.user import Role
from app.services.daraja_client import INVALID_PHONE, DarajaRejected, DarajaUnavailable, QueryOutcome
from app.utils.clock import utc_now
from tests.payment_helpers import CALLBACK_TOKEN, PaymentTestCase, accepted, mock_push, mock_query, query_result


class StartPaymentTestCase(PaymentTestCase):

    def test_monthly_pushes_the_quote_to_the_verified_phone(self):
        with mock_push() as push:
            response = self.start(self.owner_headers())
        self.assertEqual(response.status_code, 202, response.get_json())
        payment = response.get_json()['payment']
        self.assertEqual({key: payment[key] for key in ('status', 'plan', 'months', 'amount_kes', 'tier', 'phone')},
                         {'status': 'PENDING', 'plan': 'MONTHLY', 'months': 1, 'amount_kes': 1500, 'tier': 'SMALL',
                          'phone': '+254*****678'})
        self.assertEqual(payment['account_reference'], self.tenant.farm_code)
        arguments = push.call_args.kwargs
        self.assertEqual((arguments['phone'], arguments['amount'], arguments['account_reference']),
                         ('254712345678', 1500, self.tenant.farm_code))
        self.assertEqual(arguments['callback_url'],
                         f'https://api.example.test/api/subscription/mpesa/callback/{CALLBACK_TOKEN}')
        row = db.session.get(SubscriptionPaymentRequest, payment['id'])
        self.assertEqual(row.checkout_request_id, 'ws_CO_0001')
        # The phone is kept only masked and hashed.
        stored = ' '.join(str(value) for value in (row.phone_masked, row.phone_hash))
        self.assertNotIn('712345678', stored)

    def test_yearly_charges_the_yearly_price_for_twelve_months(self):
        with mock_push() as push:
            payment = self.start(self.owner_headers(), {'plan': 'YEARLY'}).get_json()['payment']
        self.assertEqual((payment['months'], payment['amount_kes']), (12, 15000))
        self.assertEqual(push.call_args.kwargs['amount'], 15000)

    def test_any_kenyan_mobile_may_pay(self):
        with mock_push() as push:
            response = self.start(self.owner_headers(), {'plan': 'MONTHLY', 'phone': '0110 123 456'})
        self.assertEqual(response.status_code, 202, response.get_json())
        self.assertEqual(push.call_args.kwargs['phone'], '254110123456')

    def test_phone_validation(self):
        headers = self.owner_headers(phone=None)
        for n, (body, reason) in enumerate((({'plan': 'MONTHLY'}, 'required'),
                                            ({'plan': 'MONTHLY', 'phone': '+447911123456'}, 'invalid'),
                                            ({'plan': 'MONTHLY', 'phone': '020 2222222'}, 'invalid'))):
            with mock_push() as push:
                response = self.start({**headers, 'Idempotency-Key': f'phone-{n}'}, body)
            self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'phone': reason}), body)
            push.assert_not_called()

    def test_plan_validation(self):
        with mock_push() as push:
            response = self.start(self.owner_headers(), {'plan': 'WEEKLY'})
        self.assertEqual((response.status_code, response.get_json()['fields']), (400, {'plan': 'invalid'}))
        push.assert_not_called()

    def test_the_idempotency_key_is_required_and_replays(self):
        headers = self.owner_headers(key=None)
        with mock_push() as push:
            self.assertEqual(self.start(headers).get_json()['code'], 'INVALID_IDEMPOTENCY_KEY')
            first = self.start({**headers, 'Idempotency-Key': 'k-1'})
            again = self.start({**headers, 'Idempotency-Key': 'k-1'})
        self.assertEqual((first.status_code, again.status_code), (202, 202))
        self.assertEqual(again.headers.get('Idempotency-Replayed'), 'true')
        self.assertEqual(push.call_count, 1)

    def test_not_configured(self):
        self.app.config['SUBSCRIPTION_MPESA_PASSKEY'] = ''
        with mock_push() as push:
            response = self.start(self.owner_headers())
        self.assertEqual((response.status_code, response.get_json()['code']), (503, 'MPESA_NOT_CONFIGURED'))
        push.assert_not_called()

    def test_daraja_refusing_the_phone(self):
        with mock_push(side_effect=DarajaRejected(INVALID_PHONE, 'Bad Request - Invalid PhoneNumber', 400)):
            response = self.start(self.owner_headers())
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['fields']), (422, 'MPESA_PHONE_REJECTED', {'phone': 'not_mpesa'}))
        self.assertEqual(SubscriptionPaymentRequest.query.one().status, PaymentStatus.FAILED)

    def test_daraja_failing(self):
        headers = self.owner_headers(key=None)
        for error in (DarajaRejected('500.003.02', 'System busy', 500), DarajaUnavailable('timeout')):
            with mock_push(side_effect=error):
                response = self.start({**headers, 'Idempotency-Key': f'k-{type(error).__name__}'})
            self.assertEqual((response.status_code, response.get_json()['code']), (502, 'MPESA_REQUEST_FAILED'))
        self.assertEqual({row.status for row in SubscriptionPaymentRequest.query}, {PaymentStatus.FAILED})


class OnePendingTestCase(PaymentTestCase):

    def _started(self, minutes_ago):
        with mock_push():
            payment = self.start(self.owner_headers()).get_json()['payment']
        row = db.session.get(SubscriptionPaymentRequest, payment['id'])
        row.created_at = utc_now() - timedelta(minutes=minutes_ago)
        db.session.commit()
        return row

    def test_a_young_pending_payment_refuses_another_without_a_query(self):
        first = self._started(minutes_ago=1)
        with mock_push() as push, mock_query() as query:
            response = self.start({**self.owner_headers(phone='+254700000002', role=Role.FARM_ADMIN),
                                   'Idempotency-Key': 'pay-2'})
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['details']),
                         (409, 'SUBSCRIPTION_PAYMENT_PENDING', {'payment_id': first.id}))
        push.assert_not_called()
        query.assert_not_called()

    def test_an_old_pending_payment_is_queried_first(self):
        first = self._started(minutes_ago=3)
        headers = {**self.owner_headers(phone='+254700000001', role=Role.FARM_ADMIN), 'Idempotency-Key': 'pay-2'}
        with mock_query(return_value=query_result(QueryOutcome.PENDING)) as query, mock_push() as push:
            self.assertEqual(self.start(headers).status_code, 409)
        self.assertEqual(query.call_count, 1)
        push.assert_not_called()

        with mock_query(return_value=query_result(QueryOutcome.FAILED, '1032')), \
                mock_push(return_value=accepted('ws_CO_2')):
            response = self.start({**headers, 'Idempotency-Key': 'pay-3'})
        self.assertEqual(response.status_code, 202, response.get_json())
        db.session.expire_all()
        self.assertEqual((first.status, first.result_code), (PaymentStatus.FAILED, '1032'))


class WhoMayPayTestCase(PaymentTestCase):

    def test_staff_without_subscription_pay_are_refused(self):
        with mock_push() as push:
            response = self.start(self.owner_headers(role=Role.FARM_MANAGER))
        self.assertEqual((response.status_code, response.get_json()['code']), (403, 'FORBIDDEN'))
        push.assert_not_called()

    def test_a_read_only_farm_can_pay_and_becomes_writable(self):
        self.make_read_only()
        headers = self.owner_headers()
        caps = self.client.get('/api/auth/me', headers=headers).get_json()['capabilities']
        self.assertIn('subscription.pay', caps)
        with mock_push():
            self.assertEqual(self.start(headers).status_code, 202)

    def test_a_not_started_farm_is_refused(self):
        self.tenant.created_at = utc_now()
        db.session.commit()
        headers = self.owner_headers()
        self.assertNotIn('subscription.pay', self.client.get('/api/auth/me', headers=headers).get_json()['capabilities'])
        with mock_push() as push:
            response = self.start(headers)
        self.assertEqual((response.status_code, response.get_json()['code']), (403, 'SUBSCRIPTION_NOT_STARTED'))
        push.assert_not_called()

    def test_exempt_tenants_are_refused(self):
        self.tenant.is_demo = True
        db.session.commit()
        with mock_push() as push:
            response = self.start(self.owner_headers())
        self.assertEqual(response.status_code, 403)
        push.assert_not_called()

    def test_nothing_is_payable_before_the_launch(self):
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = None
        with mock_push() as push:
            self.assertEqual(self.start(self.owner_headers()).status_code, 403)
        push.assert_not_called()

    def test_amounts_are_frozen_at_start(self):
        with mock_push():
            payment = self.start(self.owner_headers()).get_json()['payment']
        row = db.session.get(SubscriptionPaymentRequest, payment['id'])
        self.assertEqual((row.amount_kes, row.tier, row.active_cows, row.price_table_date.isoformat()),
                         (Decimal('1500'), 'SMALL', 0, '2026-01-01'))
