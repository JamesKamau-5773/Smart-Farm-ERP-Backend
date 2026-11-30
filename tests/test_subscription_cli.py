"""flask subscription status / record-payment / comp / revoke / refund-note."""
from datetime import timedelta
from decimal import Decimal

from app import db
from app.models.audit import AuditLog
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_cow

REASON = 'Pilot farm in the Kiambu cohort.'


class SubscriptionCliTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today() - timedelta(days=1)
        # Created before the launch: the derived trial, with no grant row.
        self.tenant.created_at = self.tenant.created_at - timedelta(days=2)
        db.session.commit()
        self.farm_id = f'tenant_{self.tenant_id}'

    def _cli(self, *args, input='y\n'):
        result = self.app.test_cli_runner().invoke(args=['subscription', *args], input=input)
        db.session.expire_all()
        return result

    def _entries(self, kind=None):
        query = SubscriptionLedgerEntry.query.filter_by(tenant_id=self.tenant_id)
        return query.filter_by(kind=kind).all() if kind else query.all()

    def _audits(self, action):
        return AuditLog.query.filter_by(action=action).all()

    def test_status_is_read_only(self):
        result = self._cli('status', '--farm', self.farm_id)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('status: TRIAL', result.output)
        self.assertIn('Ledger: no entries (derived trial)', result.output)
        self.assertEqual(self._entries(), [])

    def test_record_payment_stores_the_quote_and_audits(self):
        for n in range(12):
            make_cow(tenant=self.tenant, tag_number=f'C-{n}')
        db.session.commit()
        dry = self._cli('record-payment', '--farm', self.farm_id, '--amount', '26000', '--months', '12',
                        '--reference', 'sk12ab34cd', '--dry-run')
        self.assertEqual(dry.exit_code, 0, dry.output)
        self.assertIn('quote: KES 25,000 (MEDIUM, 12 active cows', dry.output)
        self.assertIn('credit: +KES 1,000', dry.output)
        self.assertEqual(self._entries(), [])

        result = self._cli('record-payment', '--farm', self.farm_id, '--amount', '26000', '--months', '12',
                           '--reference', 'sk12ab34cd')
        self.assertEqual(result.exit_code, 0, result.output)
        payment = self._entries(LedgerKind.PAYMENT)[0]
        self.assertEqual((payment.amount_kes, payment.quoted_amount_kes, payment.tier, payment.active_cows,
                          payment.reference), (Decimal('26000'), Decimal('25000'), 'MEDIUM', 12, 'SK12AB34CD'))
        audit = self._audits('SUBSCRIPTION_PAYMENT_RECORDED')[0]
        self.assertEqual(audit.entity_id, self.tenant_id)
        self.assertIn('SK12AB34CD', audit.new_value)

        again = self._cli('record-payment', '--farm', self.farm_id, '--amount', '26000', '--months', '12',
                          '--reference', 'SK12AB34CD')
        self.assertNotEqual(again.exit_code, 0)
        self.assertIn('already recorded', again.output)

    def test_a_payment_below_the_quote_is_refused(self):
        result = self._cli('record-payment', '--farm', self.farm_id, '--amount', '1000', '--months', '1',
                           '--reference', 'QWE123')
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn('less than the quote, KES 1,500', result.output)
        self.assertEqual(self._entries(), [])

    def test_comp_limits_and_revoke(self):
        too_long = self._cli('comp', '--farm', self.farm_id, '--days', '91', '--reason', REASON)
        self.assertIn('between 1 and 90', too_long.output)
        no_reason = self._cli('comp', '--farm', self.farm_id, '--days', '10', '--reason', 'x')
        self.assertIn('--reason must explain', no_reason.output)

        self.assertEqual(self._cli('comp', '--farm', self.farm_id, '--days', '90', '--reason', REASON).exit_code, 0)
        self.assertEqual(self._cli('comp', '--farm', self.farm_id, '--days', '20', '--reason', REASON).exit_code, 0)
        comps = self._entries(LedgerKind.COMP)
        self.assertEqual(sorted(c.days for c in comps), [20, 90])
        self.assertEqual(len(self._audits('SUBSCRIPTION_COMP_GRANTED')), 2)

        revoked = self._cli('revoke', '--entry', str(comps[0].id), '--reason', 'Granted to the wrong farm.')
        self.assertEqual(revoked.exit_code, 0, revoked.output)
        self.assertEqual(self._entries(LedgerKind.REVOCATION)[0].revokes_entry_id, comps[0].id)
        twice = self._cli('revoke', '--entry', str(comps[0].id), '--reason', 'Granted to the wrong farm.')
        self.assertIn('already revoked', twice.output)
        self.assertEqual(len(self._audits('SUBSCRIPTION_ENTRY_REVOKED')), 1)

    def test_only_payments_and_comps_can_be_revoked(self):
        self._cli('refund-note', '--farm', self.farm_id, '--amount', '500', '--reference', 'RF1',
                  '--reason', 'Overpaid by mistake.')
        note = self._entries(LedgerKind.REFUND_NOTE)[0]
        self.assertEqual(note.amount_kes, Decimal('500'))
        self.assertEqual(len(self._audits('SUBSCRIPTION_REFUND_NOTED')), 1)
        result = self._cli('revoke', '--entry', str(note.id), '--reason', 'Trying to undo a note.')
        self.assertIn('Only a payment or a comp can be revoked', result.output)

    def test_cancelling_changes_nothing(self):
        result = self._cli('comp', '--farm', self.farm_id, '--days', '5', '--reason', REASON, input='n\n')
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(self._entries(), [])
        self.assertEqual(self._audits('SUBSCRIPTION_COMP_GRANTED'), [])

    def test_exempt_and_unknown_farms_are_refused(self):
        from app.services.platform_tenant import PlatformTenant

        platform = PlatformTenant.get_or_create()
        db.session.commit()
        exempt = self._cli('comp', '--farm', f'tenant_{platform.id}', '--days', '5', '--reason', REASON)
        self.assertIn('exempt', exempt.output)
        unknown = self._cli('status', '--farm', 'tenant_9999')
        self.assertIn('No farm', unknown.output)
