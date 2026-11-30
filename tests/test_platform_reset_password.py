"""flask platform reset-password: server-only password reset for the super admin."""
import ast
import pathlib

from app import db
from app.models.audit import AuditLog
from app.models.mfa import MfaSession, UserMfaCredential, UserMfaRecoveryCode
from app.models.user import Role, User
from app.services.platform_account_service import SUPER_ADMIN_PASSWORD_RESET
from app.services.totp_service import TotpService
from tests.base import BaseTestCase

REASON = 'Admin forgot the password; reset from the Render shell.'
NEW_PASSWORD = 'Meadow-Lantern-4821!'
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class ResetPasswordTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers, self.secret, _ = self.platform_admin_session()

    def _cli(self, *args, input=None):
        result = self.app.test_cli_runner().invoke(args=['platform', 'reset-password', *args], input=input)
        db.session.expire_all()
        return result

    def _admin(self):
        return User.query.filter_by(role=Role.SUPER_ADMIN).one()

    def _typed(self, first, second=None, confirm='y'):
        return f'{first}\n{second if second is not None else first}\n{confirm}\n'

    def test_sets_the_password_ends_sessions_and_keeps_2fa(self):
        admin = self._admin()
        version, old_hash = admin.token_version, admin.password_hash
        self.assertGreater(MfaSession.query.filter_by(user_id=admin.id).count(), 0)

        result = self._cli('--reason', REASON, input=self._typed(NEW_PASSWORD))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn(NEW_PASSWORD, result.output)

        admin = self._admin()
        self.assertNotEqual(admin.password_hash, old_hash)
        self.assertEqual(admin.token_version, version + 1)
        self.assertFalse(admin.requires_password_reset)
        self.assertEqual(MfaSession.query.filter_by(user_id=admin.id).count(), 0)
        self.assertIsNotNone(db.session.get(UserMfaCredential, admin.id))
        self.assertEqual(UserMfaRecoveryCode.query.filter_by(user_id=admin.id).count(), 10)

        # Every old session is over; the new password signs in and 2FA is asked for, not re-enrolled.
        self.client.delete_cookie('access_token_cookie')
        self.assertEqual(self.client.get('/api/auth/me', headers=self.headers).status_code, 401)
        old = self.client.post('/api/auth/login', json={'username': 'platform_admin', 'password': 'password'})
        self.assertEqual(old.status_code, 401)
        login = self.client.post('/api/auth/login', json={'username': 'platform_admin', 'password': NEW_PASSWORD})
        self.assertEqual(login.status_code, 200)
        pending = {'Authorization': f"Bearer {login.get_json()['access_token']}"}
        code = TotpService.code_at(self.secret, TotpService.current_step() + 1)
        verified = self.client.post('/api/auth/mfa/verify', json={'code': code}, headers=pending)
        self.assertEqual(verified.status_code, 200, verified.get_json())

    def test_audit_entry_has_the_reason_and_never_the_password(self):
        self._cli('--reason', REASON, input=self._typed(NEW_PASSWORD))
        entry = AuditLog.query.filter_by(action=SUPER_ADMIN_PASSWORD_RESET).one()
        self.assertIsNone(entry.user_id)
        self.assertEqual(entry.entity_id, self._admin().id)
        self.assertIn(REASON, str(entry.new_value))
        self.assertNotIn(NEW_PASSWORD, str(entry.new_value))
        self.assertNotIn(self._admin().password_hash, str(entry.new_value))

    def _assert_unchanged(self, result):
        self.assertNotEqual(result.exit_code, 0, result.output)
        self.assertIn('Nothing was changed', result.output)
        self.assertTrue(self._admin().check_password('password'))
        self.assertEqual(AuditLog.query.filter_by(action=SUPER_ADMIN_PASSWORD_RESET).count(), 0)

    def test_weak_password_is_refused_with_the_reasons(self):
        result = self._cli('--reason', REASON, input=self._typed('short'))
        self._assert_unchanged(result)
        self.assertIn('password policy', result.output)

    def test_mismatched_confirmation_changes_nothing(self):
        result = self._cli('--reason', REASON, input=f'{NEW_PASSWORD}\nsomething-else\n')
        self.assertNotEqual(result.exit_code, 0)
        self.assertTrue(self._admin().check_password('password'))

    def test_short_reason_declined_prompt_and_dry_run_change_nothing(self):
        self._assert_unchanged(self._cli('--reason', 'short', input=self._typed(NEW_PASSWORD)))
        self._assert_unchanged(self._cli('--reason', REASON, input=self._typed(NEW_PASSWORD, confirm='n')))
        dry = self._cli('--reason', REASON, '--dry-run')
        self.assertEqual(dry.exit_code, 0, dry.output)
        self.assertIn('Dry run: nothing was changed.', dry.output)
        self.assertIn('two-factor authentication stays enrolled', dry.output)
        self.assertTrue(self._admin().check_password('password'))



class NotOverHttpTestCase(BaseTestCase):

    def test_refused_without_a_super_admin(self):
        result = self.app.test_cli_runner().invoke(args=['platform', 'reset-password', '--reason', REASON])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn('There is no super admin.', result.output)

    def test_no_route_reaches_the_reset(self):
        for path in sorted((REPO_ROOT / 'app/api').rglob('*.py')):
            source = path.read_text()
            names = {getattr(node, 'attr', None) for node in ast.walk(ast.parse(source))}
            self.assertNotIn('plan_reset_password', names, path)
        rules = [rule.rule for rule in self.app.url_map.iter_rules()]
        self.assertFalse([rule for rule in rules if 'reset-password' in rule and 'platform' in rule])
