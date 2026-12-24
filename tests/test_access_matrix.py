"""What each protected action allows, per role and page access, at the real routes.

tests/fixtures/access_matrix.json was recorded from the routes BEFORE the policy registry existed
(WRITE_ACCESS_MATRIX=1 adds the actions it lacks and keeps what it has). The test asserts that the routes still allow exactly the same
(apart from the documented unit-helper change) and that GET /api/auth/me lists an action in
`capabilities` exactly when its route allows it.
"""
import json
import os
import pathlib

from flask_jwt_extended import create_access_token

from app import db
from app.models.user import Role
from app.services.page_access import ROLE_DEFAULT_PAGE_ACCESS, PAGE_ACCESS
from app.utils.jwt_payload import public_tenant_id
from tests.base import BaseTestCase
from tests.factories import make_tenant

FIXTURE = pathlib.Path(__file__).with_name('fixtures') / 'access_matrix.json'
WRITE = os.environ.get('WRITE_ACCESS_MATRIX') == '1'

FARM_ROLES = [Role.FARMER, Role.ADMIN, Role.FARM_ADMIN, Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND,
              Role.VET, Role.CUSTOMER]
SUBJECTS = FARM_ROLES + ['FARMER@cooperative', Role.SUPER_ADMIN]
CASES = ('default', 'page_removed', 'page_granted')

# action -> (page the route is gated by, page an explicit grant unlocks, requests that reach the check)
ACTIONS = {
    'milk.release': ('medical', 'medical', [('put', '/api/clinical/cows/999/hardlock', {'json': {}}),
                                            ('put', '/api/clinical/livestock/999/hardlock', {'json': {}})]),
    'milk.hold.record': ('safety', 'safety', [('post', '/api/safety/holds', {'json': {}})]),
    'milk.test.record': ('safety', 'safety', [('post', '/api/safety/milk-tests', {'json': {}})]),
    'ledger.correct': ('finance', 'finance', [('post', '/api/finance/transactions/999/corrections', {'json': {}}),
                                              ('post', '/api/transactions/999/corrections', {'json': {}}),
                                              ('post', '/api/finance/transactions/999/convert-to-payment', {'json': {}})]),
    'ledger.receipt_photo.add': ('finance', 'finance', [('post', '/api/finance/transactions/999/attachments', {})]),
    # Recorded while the archive routes still used role_required(FARMER).
    'herd.animal.archive': ('herd', 'herd', [('delete', '/api/animals/999', {}), ('delete', '/api/herd/999', {})]),
    # The same people as changing her milking status in the edit form.
    'herd.animal.dry_off': ('herd', 'herd', [('patch', '/api/animals/999', {'json': {}}),
                                             ('post', '/api/animals/999/dry-off', {'json': {}}),
                                             ('post', '/api/animals/999/still-milking', {})]),
    # The owner's own; given to a person, never with a role or page (tests/test_calving_undo_access.py).
    'herd.calving.undo': ('herd', 'herd', [('post', '/api/animals/999/calvings/999/undo', {'json': {'reason': 'x'}})]),
    'inventory.item.archive': ('inventory', 'inventory', [('post', '/api/inventory/items/999/archive', {})]),
    'inventory.item.restore': ('inventory', 'inventory', [('post', '/api/inventory/items/999/restore', {})]),
    'staff.onboard': ('member_admin', 'member_admin', [('post', '/api/onboarding/invite', {'json': {}}),
                                                       ('post', '/api/onboarding/provision', {'json': {}})]),
    'members.invite': ('member_admin', 'member_admin', [('post', '/api/tenant/members/invite', {'json': {}}),
                                                        ('post', '/api/tenant/members/import', {}),
                                                        ('post', '/api/tenant/members/import-csv', {})]),
    'units.list': ('feeding', 'feeding', [('get', '/api/units/conversions', {}),
                                         ('get', '/api/v1/nutrition/units/conversions', {})]),
    'units.save': ('feeding', 'feed', [('post', '/api/units/conversions', {'json': {}}),
                                      ('post', '/api/v1/nutrition/units/conversions', {'json': {}})]),
    'production.yield.verify': ('production', 'production', [('patch', '/api/production/yield/999/verify', {})]),
    'tasks.complete': ('tasks', 'tasks', [('post', '/api/v1/tasks/999/complete', {'json': 'SELF'})]),
    'staff.password_reset': (None, None, [('post', '/api/tenant/users/TARGET/password-reset', {})]),
    'farm.settings.update': (None, None, [('patch', '/api/farm/settings', {'json': {}})]),
    # Named in Phase 1d (BR-037), recorded while the routes still used role_required.
    'inventory.item.data_fix': ('inventory', 'inventory', [('post', '/api/inventory/items/999/data-fixes', {'json': {}})]),
    'inventory.movement.record': ('inventory', 'inventory', [('post', '/api/inventory/movements', {'json': {}})]),
    # Its own gate (not the breeding page of its path); an explicit breeding grant also opens it.
    'breeding.heats_due.view': (None, 'breeding', [('get', '/api/v1/breeding/heats-due', {})]),
    'breeding.heat_observation.create': (None, 'breeding', [('post', '/api/v1/breeding/heat-observations', {'json': {}})]),
    # Named with the receipt template (finance.receipt.view), recorded while the routes still used
    # role_required(FARMER, FARM_HAND). The preview route, new then, is checked against the GET
    # route in tests/test_receipt_preview.py.
    'finance.receipt.view': ('finance', 'finance', [('get', '/api/finance/receipts/999', {}),
                                                    ('get', '/api/finance/receipts/999/pdf', {})]),
}

# Agreed in Phase 1b: unit helpers are gated by the feeding page (and saving by the feed page)
# on both paths. Before, /api/units/conversions had no page gate and the v1 path used `feed`.
# Agreed in Phase 1b: milk.release is for farm administrators and vets only; a page grant no
# longer lets another role release.
CHANGED = {'units.list', 'units.save', 'milk.release'}
MILK_RELEASE_SUBJECTS = {Role.FARMER, 'FARMER@cooperative', Role.FARM_ADMIN, Role.ADMIN, Role.VET}
# Added in Phase 1c (not in the recorded fixture): who may change the farm's settings.
HEAT_ALERT_ROLES = {Role.FARMER, 'FARMER@cooperative', Role.ADMIN, Role.FARM_ADMIN, Role.FARM_MANAGER,
                    Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET}
NEW = {'farm.settings.update': {Role.FARMER, Role.FARM_ADMIN, Role.ADMIN},
       # Added with heat alerts for farm hands: every farm role with default pages but CUSTOMER.
       'breeding.heats_due.view': HEAT_ALERT_ROLES,
       # Added so farm hands can record heats (a cow still in the herd only, without the breeding page).
       'breeding.heat_observation.create': HEAT_ALERT_ROLES,
       'herd.calving.undo': {Role.FARMER, 'FARMER@cooperative'}}
# Routes added to a recorded action later, so the fixture (the "before") has no answer for them. Each
# must answer exactly as the action's recorded routes do ("paths disagree" below).
ADDED_ROUTES = {'ledger.correct': {'POST /api/finance/transactions/999/convert-to-payment'}}
# Agreed in Phase 1d: the member dashboard (a frontend page of links, no route) opens to every
# farm member with pages. Before, the frontend showed it to FARMER only.
MEMBER_DASHBOARD_BEFORE = {Role.FARMER, 'FARMER@cooperative'}
MEMBER_DASHBOARD_GAINS = {Role.ADMIN, Role.FARM_ADMIN, Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET}


def _implying(page):
    """The page plus every page that includes it (feed includes feeding)."""
    from app.services.page_access import PAGE_IMPLIES

    return {page} | {key for key, implied in PAGE_IMPLIES.items() if page in implied}


class AccessMatrixTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.coop = make_tenant(name='Coop', tenant_type='cooperative')
        db.session.commit()
        self.platform_headers, _, _ = self.platform_admin_session()
        # Sessions by bearer header only: a cookie from the sign-in above would win over the header.
        self.client = self.app.test_client(use_cookies=False)
        self.users = {}
        for subject in SUBJECTS:
            if subject == Role.SUPER_ADMIN:
                continue
            role, _, place = subject.partition('@')
            self.users[subject] = self.create_user(username=f'u_{role.lower()}_{place or "single"}', password='password',
                                                   role=role, tenant=self.coop if place else self.tenant)
        self.target = self.create_user(username='reset_target', password='password', role=Role.CUSTOMER)
        self.coop_target = self.create_user(username='coop_target', password='password', role=Role.CUSTOMER, tenant=self.coop)

    def _headers(self, subject):
        if subject == Role.SUPER_ADMIN:
            return self.platform_headers
        user = self.users[subject]
        token = create_access_token(identity=str(user.id), additional_claims={
            'tenant_id': public_tenant_id(user.tenant_id), 'token_version': user.token_version or 0})
        return {'Authorization': f'Bearer {token}'}

    def _set_pages(self, subject, case, page, grant):
        if subject == Role.SUPER_ADMIN:
            return
        user = self.users[subject]
        defaults = set(ROLE_DEFAULT_PAGE_ACCESS.get(user.role, []))
        if case == 'default':
            user.page_access = None
        elif case == 'page_removed':
            user.page_access = sorted(defaults - _implying(page)) if page else None
        else:
            user.page_access = sorted(defaults | ({page, grant} - {None})) if page or grant else None
            assert set(user.page_access or []) <= set(PAGE_ACCESS)
        db.session.commit()

    def _route_allows(self, subject, method, path, kwargs):
        user = self.users.get(subject)
        if 'TARGET' in path:
            target = self.coop_target if subject.endswith('@cooperative') else self.target
            path = path.replace('TARGET', str(target.id))
        if kwargs.get('json') == 'SELF':
            self_id = user.id if user else 0
            tenant_id = user.tenant_id if user else self.tenant.id
            kwargs = {'json': {'tenant_id': tenant_id, 'user_id': self_id}}
        response = getattr(self.client, method)(path, headers=self._headers(subject), **kwargs)
        self.assertNotIn(response.status_code, (401, 405, 500), (subject, method, path, response.get_json()))
        return response.status_code != 403

    def _capabilities(self, subject):
        response = self.client.get('/api/auth/me', headers=self._headers(subject))
        self.assertEqual(response.status_code, 200, response.get_json())
        return set(response.get_json().get('capabilities', []))

    def test_routes_and_me_agree_and_nothing_changed(self):
        observed = {}
        mismatches = []
        for name, (page, grant, requests) in ACTIONS.items():
            for subject in SUBJECTS:
                for case in CASES:
                    self._set_pages(subject, case, page, grant)
                    results = {f'{m.upper()} {p}': self._route_allows(subject, m, p, dict(kw)) for m, p, kw in requests}
                    observed.setdefault(name, {}).setdefault(subject, {})[case] = results
                    if WRITE:
                        continue
                    allowed = set(results.values())
                    if len(allowed) != 1:
                        mismatches.append(f'{name} {subject} {case}: paths disagree {results}')
                        continue
                    if (name in self._capabilities(subject)) != allowed.pop():
                        mismatches.append(f'{name} {subject} {case}: /me says the opposite of the route')
        if WRITE:
            # Records only actions the fixture lacks: what is recorded stays the "before".
            recorded = json.loads(FIXTURE.read_text()) if FIXTURE.exists() else {}
            for name, answers in observed.items():
                if name not in recorded and name not in NEW:
                    recorded[name] = answers
            FIXTURE.parent.mkdir(exist_ok=True)
            FIXTURE.write_text(json.dumps(recorded, indent=1, sort_keys=True) + '\n')
            self.skipTest('access matrix recorded')
        recorded = json.loads(FIXTURE.read_text())
        for name in ACTIONS:
            if name in NEW:
                allowed = {subject for subject in SUBJECTS if any(observed[name][subject]['default'].values())}
                self.assertEqual(allowed, NEW[name], name)
            elif name not in CHANGED:
                self.assertEqual(self._without_added_routes(name, observed[name]), recorded[name], f'{name}: what the backend allows changed')
        self.assertEqual(mismatches, [])
        self._assert_unit_helper_change(observed, recorded)
        self._assert_milk_release_change(observed, recorded)
        self._assert_member_dashboard_change()

    @staticmethod
    def _without_added_routes(name, answers):
        added = ADDED_ROUTES.get(name, set())
        return {subject: {case: {route: allowed for route, allowed in results.items() if route not in added}
                          for case, results in cases.items()} for subject, cases in answers.items()}

    def _assert_unit_helper_change(self, observed, recorded):
        """The agreed change, stated exactly: same answer on both paths, by feeding/feed pages."""
        for subject in SUBJECTS:
            for case in CASES:
                listed = observed['units.list'][subject][case]['GET /api/units/conversions']
                saved = observed['units.save'][subject][case]['POST /api/units/conversions']
                old_list = recorded['units.list'][subject][case]['GET /api/units/conversions']
                if subject == Role.VET and case == 'default':
                    self.assertTrue(old_list)
                    self.assertFalse(listed, 'vets lose the unit list (no feeding page by default)')
                if subject == Role.SUPER_ADMIN:
                    self.assertFalse(listed or saved)
                if subject == Role.FARMER and case == 'default':
                    self.assertTrue(listed and saved)

    def _assert_milk_release_change(self, observed, recorded):
        """The agreed change, stated exactly: the listed roles keep what they had; every other role
        is refused whatever pages it has."""
        for subject in SUBJECTS:
            if subject in MILK_RELEASE_SUBJECTS:
                self.assertEqual(observed['milk.release'][subject], recorded['milk.release'][subject], subject)
            else:
                for case in CASES:
                    self.assertFalse(any(observed['milk.release'][subject][case].values()), (subject, case))

    def _assert_member_dashboard_change(self):
        """Who may open the member dashboard, with default pages: everyone with pages."""
        for subject in SUBJECTS:
            self._set_pages(subject, 'default', None, None)
        allowed = {subject for subject in SUBJECTS if 'member_dashboard.view' in self._capabilities(subject)}
        self.assertEqual(allowed, MEMBER_DASHBOARD_BEFORE | MEMBER_DASHBOARD_GAINS)
        self.assertNotIn(Role.CUSTOMER, allowed)
        self.assertNotIn(Role.SUPER_ADMIN, allowed)
