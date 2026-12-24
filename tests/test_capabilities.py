"""Capabilities in GET /api/auth/me come from the policy registry, and are documented from it."""
import pathlib
import unittest

from app import db
from app.models.user import Role
from app.services import access_policy
from app.services.capability_docs import DOCS_PATH, render
from app.services.demo_account import DemoAccount
from app.services.demo_seed_service import DemoSeedService
from tests.base import BaseTestCase

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REQUIRED = {'milk.release', 'milk.hold.record', 'milk.test.record', 'ledger.correct', 'ledger.receipt_photo.add',
            'inventory.item.archive', 'inventory.item.restore', 'staff.onboard', 'members.invite', 'units.list',
            'units.save', 'production.yield.verify', 'tasks.complete', 'staff.password_reset', 'farm.settings.update',
            'inventory.item.data_fix', 'inventory.movement.record', 'member_dashboard.view', 'reports.financial',
            'notifications.view', 'breeding.heats_due.view', 'breeding.heat_observation.create',
            'finance.receipt.view', 'herd.animal.archive', 'herd.animal.dry_off', 'herd.calving.undo',
            'staff.calving_undo.grant', 'customers.balance.adjust', 'customers.archive'}


class RegistryTestCase(unittest.TestCase):

    def test_docs_are_generated_from_the_registry(self):
        self.assertEqual((REPO_ROOT / DOCS_PATH).read_text(), render(), 'Run `flask capabilities docs`')

    def test_the_actions_the_frontend_gates_are_registered(self):
        names = {action.name for action in access_policy.actions()}
        self.assertLessEqual(REQUIRED, names)
        self.assertEqual(len(names), len(access_policy.actions()))
        for action in access_policy.actions():
            self.assertRegex(action.name, r'^[a-z_]+(\.[a-z_]+)+$')
            self.assertTrue(action.description)


class MeCapabilitiesTestCase(BaseTestCase):

    def _capabilities(self, headers):
        response = self.client.get('/api/auth/me', headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.get_json()['capabilities']

    def test_farm_owner_has_every_action_of_a_single_farm(self):
        caps = self._capabilities(self.get_auth_headers(Role.FARMER))
        self.assertEqual(caps, sorted(caps))
        self.assertEqual(set(caps), REQUIRED)

    def test_farm_hand_has_the_daily_actions_only(self):
        self.assertEqual(set(self._capabilities(self.get_auth_headers(Role.FARM_HAND))),
                         {'tasks.complete', 'units.list', 'member_dashboard.view', 'breeding.heats_due.view',
                          'breeding.heat_observation.create',
                          # The herd page is theirs, and with it the drying reminders.
                          'herd.animal.archive', 'herd.animal.dry_off', 'notifications.view'})

    def test_page_access_changes_capabilities_live(self):
        headers = self.get_auth_headers(Role.FARM_HAND)
        self.auth_user.page_access = ['tasks', 'feeding', 'safety']
        db.session.commit()
        # The breeding.* actions are FARM_HAND role defaults, not tied to a page the owner removes.
        self.assertEqual(set(self._capabilities(headers)), {'tasks.complete', 'units.list', 'milk.hold.record', 'milk.test.record',
                                                         'member_dashboard.view', 'breeding.heats_due.view',
                                                         'breeding.heat_observation.create'})

    def test_platform_admin_has_no_farm_actions(self):
        headers, _, _ = self.platform_admin_session()
        self.client.delete_cookie('access_token_cookie')
        self.assertEqual(self._capabilities(headers), ['staff.password_reset'])


class FarmRulesTestCase(BaseTestCase):
    """The farm-wide rule hook (Phase 2 adds subscription read-only here): today the demo."""

    def test_the_demo_has_read_capabilities_only_and_the_routes_agree(self):
        self.app.config['DEMO_ENABLED'] = True
        DemoSeedService.seed()
        client = self.app.test_client(use_cookies=False)
        session = client.post('/api/auth/demo', environ_base={'REMOTE_ADDR': '10.99.0.1'})
        self.assertEqual(session.status_code, 200, session.get_json())
        headers = {'Authorization': f"Bearer {session.get_json()['access_token']}"}
        caps = set(client.get('/api/auth/me', headers=headers).get_json()['capabilities'])
        writes = {a.name for a in access_policy.actions() if a.writes}
        self.assertFalse(caps & writes, caps)
        self.assertIn('units.list', caps)
        refused = client.post('/api/inventory/items/1/archive', headers=headers)
        self.assertEqual((refused.status_code, refused.get_json()['code']), (403, 'DEMO_READ_ONLY'))
        self.assertTrue(DemoAccount.is_demo_actor(DemoAccount.owner().id))
