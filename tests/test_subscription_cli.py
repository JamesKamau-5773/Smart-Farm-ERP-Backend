"""flask subscription status / record-payment / comp / revoke / refund-note."""
from datetime import timedelta
from decimal import Decimal

from app import db
from app.models.audit import AuditLog
from app.models.auth import ChallengePurpose, VerificationChallenge
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.tenant import Tenant
from app.models.user import Role, User
from app.services import subscription_service
from app.utils.clock import farm_day_bounds, farm_today, to_farm_date, utc_now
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


class BackfillTrialsTestCase(BaseTestCase):
    """flask subscription backfill-trials: dry run by default, --apply writes, idempotent, counts only."""

    def setUp(self):
        super().setUp()
        self.launch = farm_today() - timedelta(days=20)
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = self.launch
        # The default tenant was created before the launch: never a grant.
        self.tenant.created_at = self.tenant.created_at - timedelta(days=40)
        self._owner(self.tenant, 'default_owner', '+254700000100')
        self.verified_day = farm_today() - timedelta(days=5)

    def _farm(self, name, *, days_ago=10, **flags):
        tenant = Tenant(name=name, tenant_type='single', **flags)
        db.session.add(tenant)
        db.session.flush()
        tenant.created_at = utc_now() - timedelta(days=days_ago)
        db.session.commit()
        return tenant

    def _owner(self, tenant, username, phone, *, verified=True, role=Role.FARMER, active=True):
        user = User(tenant_id=tenant.id, identifier=f'{username}_id', username=username, name=username.title(),
                    phone_number=phone, phone_verified=verified, role=role, is_active=active)
        user.set_unusable_password()
        db.session.add(user)
        db.session.commit()
        return user

    def _proof(self, user, day):
        """A consumed WhatsApp verification of the user's phone on farm day ``day``."""
        at = farm_day_bounds(day)[0] + timedelta(hours=9)
        db.session.add(VerificationChallenge(
            public_id=f'pv_{user.id}', user_id=user.id, purpose=ChallengePurpose.PHONE_VERIFICATION,
            channel='whatsapp', target=user.phone_number, secret_hash='x' * 64, expires_at=at,
            verified_at=at, consumed_at=at, created_at=at))
        db.session.commit()

    def _grant(self, tenant):
        return SubscriptionLedgerEntry.query.filter_by(tenant_id=tenant.id, kind=LedgerKind.TRIAL_GRANT).one_or_none()

    def _run(self, *args):
        result = self.app.test_cli_runner().invoke(args=['subscription', 'backfill-trials', *args])
        db.session.expire_all()
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_dry_run_then_apply_then_idempotent(self):
        proven = self._farm('Proven')
        proven_owner = self._owner(proven, 'proven', '+254700000101')
        self._proof(proven_owner, self.verified_day)
        no_record = self._farm('No record')
        self._owner(no_record, 'no_record', '+254700000102')
        unverified = self._farm('Unverified')
        self._owner(unverified, 'unverified', '+254700000103', verified=False)
        granted = self._farm('Already granted')
        self._owner(granted, 'granted', '+254700000104')
        existing = SubscriptionLedgerEntry(tenant_id=granted.id, kind=LedgerKind.TRIAL_GRANT, days=30)
        db.session.add(existing)
        before_launch = self._farm('Before launch', days_ago=30)
        self._owner(before_launch, 'early', '+254700000105')
        demo = self._farm('Demo', is_demo=True)
        self._owner(demo, 'demo_owner', '+254700000106')
        platform = self._farm('Platform', is_platform=True)
        # Only the super admin may be active there; the backfill ignores is_active, so only the
        # exemption keeps this farm out.
        self._owner(platform, 'platform_owner', '+254700000107', active=False)
        db.session.commit()

        dry = self._run()
        self.assertIn('with no trial grant: 3', dry)
        self.assertIn('grant to write: 2', dry)
        self.assertIn('counted from today (no verification record): 1', dry)
        self.assertIn('not verified (stays NOT_STARTED until it is): 1', dry)
        self.assertIn('Dry run', dry)
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.TRIAL_GRANT).count(), 1)
        self.assertEqual(self._audits('SUBSCRIPTION_TRIAL_BACKFILLED'), [])
        for secret in ('+2547', 'Proven', 'proven'):   # counts only: no phone, farm or name
            self.assertNotIn(secret, dry)

        applied = self._run('--apply')
        self.assertIn('grant written: 2', applied)
        proven_grant, other_grant = self._grant(proven), self._grant(no_record)
        self.assertEqual((proven_grant.days, to_farm_date(proven_grant.effective_at)), (30, self.verified_day))
        self.assertEqual(to_farm_date(other_grant.effective_at), farm_today())
        self.assertEqual(self._grant(granted).id, existing.id)
        for skipped in (unverified, before_launch, demo, platform, self.tenant):
            self.assertIsNone(self._grant(skipped), skipped.name)
        self.assertEqual(len(self._audits('SUBSCRIPTION_TRIAL_BACKFILLED')), 2)
        self.assertEqual(subscription_service.compute_state(db.session.get(Tenant, proven.id)).status, 'TRIAL')

        again = self._run('--apply')
        self.assertIn('with no trial grant: 1', again)   # only the unverified farm is left
        self.assertIn('grant written: 0', again)
        self.assertEqual(SubscriptionLedgerEntry.query.filter_by(kind=LedgerKind.TRIAL_GRANT).count(), 3)
        self.assertEqual(len(self._audits('SUBSCRIPTION_TRIAL_BACKFILLED')), 2)

    def test_refused_without_a_launch_date(self):
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = None
        result = self.app.test_cli_runner().invoke(args=['subscription', 'backfill-trials', '--apply'])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn('SUBSCRIPTION_LAUNCH_DATE is not set', result.output)

    def _audits(self, action):
        return AuditLog.query.filter_by(action=action).all()
