"""Paying by M-Pesa outside the app: the farm enters its M-Pesa code, the platform admin confirms it.

GET/POST /api/subscription/manual-payments and /api/subscription/admin/payment-claims/...
"""
from datetime import timedelta

from app import db
from app.models.audit import AuditLog
from app.models.subscription import ClaimStatus, LedgerKind, SubscriptionLedgerEntry, SubscriptionPaymentClaim
from app.models.tenant import Tenant
from app.models.user import Role
from app.services import subscription_service
from app.utils.clock import farm_today, utc_now
from tests.payment_helpers import PaymentTestCase

MANUAL_CONFIG = {'SUBSCRIPTION_MANUAL_MPESA_PHONE': '0700000001', 'SUBSCRIPTION_MANUAL_MPESA_NAME': 'Maziwa Smart'}
CODE = 'TLA1B2C3D4'
URL = '/api/subscription/manual-payments'


class PaymentClaimTestCase(PaymentTestCase):

    def setUp(self):
        super().setUp()
        self.app.config.update(MANUAL_CONFIG)

    def claim(self, headers, **body):
        payload = {'plan': 'MONTHLY', 'mpesa_code': CODE, 'amount_kes': 1500, **body}
        return self.client.post(URL, json=payload, headers=headers)

    def farm_headers(self):
        """The farm owner's session, signed in once per test."""
        if not hasattr(self, '_farm_headers'):
            self._farm_headers = self.owner_headers(key=None)
        return self._farm_headers

    def admin_headers(self):
        return self.platform_admin_session()[0]


class FarmSubmitsTestCase(PaymentClaimTestCase):

    def test_instructions_come_from_config(self):
        body = self.client.get(URL, headers=self.farm_headers()).get_json()
        self.assertEqual(body['instructions'], {'method': 'SEND_MONEY', 'number': '0700000001',
                                                'account_number': None, 'name': 'Maziwa Smart'})
        self.assertEqual(body['claims'], [])
        self.assertTrue(body['prompt_available'])   # PaymentTestCase sets up the M-Pesa prompt too

    def test_paybill_wins_and_uses_the_farm_code_as_account(self):
        self.app.config['SUBSCRIPTION_MANUAL_MPESA_PAYBILL'] = '247247'
        instructions = self.client.get(URL, headers=self.farm_headers()).get_json()['instructions']
        self.assertEqual((instructions['method'], instructions['number'], instructions['account_number']),
                         ('PAYBILL', '247247', self.tenant.farm_code))

    def test_not_configured(self):
        self.app.config['SUBSCRIPTION_MANUAL_MPESA_PHONE'] = None
        headers = self.farm_headers()
        self.assertIsNone(self.client.get(URL, headers=headers).get_json()['instructions'])
        response = self.claim(headers)
        self.assertEqual((response.status_code, response.get_json()['code']), (503, 'MANUAL_PAYMENT_NOT_CONFIGURED'))

    def test_claim_freezes_the_quote_and_credits_nothing(self):
        response = self.claim(self.farm_headers(), mpesa_code=' tla1 b2c3d4 ')
        self.assertEqual(response.status_code, 201, response.get_json())
        claim = response.get_json()['claim']
        self.assertEqual({key: claim[key] for key in ('status', 'plan', 'months', 'amount_kes', 'quoted_amount_kes',
                                                      'tier', 'mpesa_code', 'paid_on')},
                         {'status': 'PENDING', 'plan': 'MONTHLY', 'months': 1, 'amount_kes': 1500,
                          'quoted_amount_kes': 1500, 'tier': 'SMALL', 'mpesa_code': CODE,
                          'paid_on': farm_today().isoformat()})
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).count(), 0)
        self.assertEqual(AuditLog.query.filter_by(action='SUBSCRIPTION_PAYMENT_CLAIM_SUBMITTED').count(), 1)

    def test_validation(self):
        headers = self.farm_headers()
        cases = (({'mpesa_code': ''}, {'mpesa_code': 'required'}), ({'mpesa_code': 'SHORT'}, {'mpesa_code': 'invalid'}),
                 ({'amount_kes': 'abc'}, {'amount_kes': 'invalid'}), ({'amount_kes': 1500.5}, {'amount_kes': 'invalid'}),
                 ({'amount_kes': True}, {'amount_kes': 'invalid'}), ({'plan': 'WEEKLY'}, {'plan': 'invalid'}),
                 ({'paid_on': (farm_today() + timedelta(days=1)).isoformat()}, {'paid_on': 'invalid'}),
                 ({'paid_on': 'yesterday'}, {'paid_on': 'invalid'}))
        for body, fields in cases:
            response = self.claim(headers, **body)
            self.assertEqual((response.status_code, response.get_json()['fields']), (400, fields), body)

    def test_below_quote(self):
        response = self.claim(self.farm_headers(), amount_kes=1000)
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['details']),
                         (422, 'PAYMENT_CLAIM_BELOW_QUOTE', {'quoted_amount_kes': 1500}))

    def test_one_pending_claim_per_farm(self):
        headers = self.farm_headers()
        first = self.claim(headers).get_json()['claim']
        response = self.claim(headers, mpesa_code='TLA1B2C3D5')
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['details']),
                         (409, 'PAYMENT_CLAIM_PENDING', {'claim_id': first['id']}))

    def test_a_code_already_in_the_ledger_is_refused(self):
        db.session.add(SubscriptionLedgerEntry(tenant_id=self.tenant_id, kind=LedgerKind.PAYMENT, months=1,
                                               amount_kes=1500, quoted_amount_kes=1500, tier='SMALL', active_cows=0,
                                               price_table_date=farm_today(), reference=CODE,
                                               effective_at=utc_now()))
        db.session.commit()
        response = self.claim(self.farm_headers())
        self.assertEqual((response.status_code, response.get_json()['code']), (409, 'PAYMENT_CLAIM_DUPLICATE_CODE'))

    def test_a_read_only_farm_may_still_claim(self):
        self.make_read_only()
        response = self.claim(self.farm_headers())
        self.assertEqual(response.status_code, 201, response.get_json())

    def test_staff_may_not_claim(self):
        response = self.claim(self.get_auth_headers(Role.FARM_HAND))
        self.assertEqual(response.status_code, 403)


class AdminDecidesTestCase(PaymentClaimTestCase):

    def submitted(self):
        response = self.claim(self.farm_headers())
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()['claim']['id']

    def test_queue_lists_pending_claims_with_the_farm(self):
        claim_id = self.submitted()
        claims = self.client.get('/api/subscription/admin/payment-claims', headers=self.admin_headers()).get_json()['claims']
        self.assertEqual([claim['id'] for claim in claims], [claim_id])
        self.assertEqual(claims[0]['farm']['farm_code'], self.tenant.farm_code)

    def test_approve_records_the_payment_and_ends_read_only(self):
        self.make_read_only()
        claim_id = self.submitted()
        response = self.client.post(f'/api/subscription/admin/payment-claims/{claim_id}/approve',
                                    headers=self.admin_headers())
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['claim']['status'], 'APPROVED')
        entry = SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT, reference=CODE).one()
        self.assertEqual((entry.tenant_id, entry.months, int(entry.amount_kes)), (self.tenant_id, 1, 1500))
        self.assertEqual(db.session.get(SubscriptionPaymentClaim, claim_id).ledger_entry_id, entry.id)
        audit = AuditLog.query.filter_by(action='SUBSCRIPTION_PAYMENT_RECORDED').one()
        self.assertIn(f"'claim_id': {claim_id}", audit.new_value)
        self.assertEqual(subscription_service.compute_state(db.session.get(Tenant, self.tenant_id)).status, 'ACTIVE')

    def test_a_decided_claim_cannot_be_decided_again(self):
        claim_id = self.submitted()
        headers = self.admin_headers()
        self.client.post(f'/api/subscription/admin/payment-claims/{claim_id}/approve', headers=headers)
        for action, body in (('approve', None), ('reject', {'reason': 'No such payment in M-Pesa'})):
            response = self.client.post(f'/api/subscription/admin/payment-claims/{claim_id}/{action}', json=body,
                                        headers=headers)
            self.assertEqual((response.status_code, response.get_json()['code']),
                             (409, 'PAYMENT_CLAIM_ALREADY_DECIDED'), action)
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).count(), 1)

    def test_reject_needs_a_reason_and_frees_the_code(self):
        claim_id = self.submitted()
        headers = self.admin_headers()
        url = f'/api/subscription/admin/payment-claims/{claim_id}/reject'
        short = self.client.post(url, json={'reason': 'no'}, headers=headers)
        self.assertEqual((short.status_code, short.get_json()['fields']), (400, {'reason': 'invalid'}))
        response = self.client.post(url, json={'reason': 'No such payment in M-Pesa'}, headers=headers)
        self.assertEqual(response.get_json()['claim']['status'], ClaimStatus.REJECTED)
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).count(), 0)
        # The farm sees why, and may enter the code again (a typo, say).
        claims = self.client.get(URL, headers=self.farm_headers()).get_json()['claims']
        self.assertEqual(claims[0]['reject_reason'], 'No such payment in M-Pesa')
        self.assertEqual(self.claim(self.farm_headers()).status_code, 201)

    def test_farm_users_cannot_reach_the_queue(self):
        claim_id = self.submitted()
        headers = self.farm_headers()
        self.assertEqual(self.client.get('/api/subscription/admin/payment-claims', headers=headers).status_code, 403)
        response = self.client.post(f'/api/subscription/admin/payment-claims/{claim_id}/approve', headers=headers)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.PAYMENT).count(), 0)
