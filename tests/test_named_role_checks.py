"""BR-037: the role checks the frontend still made are named in the registry and sent with the
session: the member dashboard, the roles a member administrator may assign, and page_access,
which every session carries (an unreadable stored value fails closed)."""
import pathlib
import re

from app import db
from app.models.user import Role, User
from app.services.access_policy import staff_roles_assignable_by
from app.services.page_access import PAGE_ACCESS, PAGE_IMPLIES, ROLE_DEFAULT_PAGE_ACCESS
from tests.base import BaseTestCase
from tests.factories import make_tenant

STAFF_ROLES = [Role.FARMER, Role.ADMIN, Role.FARM_ADMIN, Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND,
               Role.VET, Role.CUSTOMER]


class _Sessions(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.client = self.app.test_client(use_cookies=False)

    def _sign_in(self, role, *, tenant=None, page_access=None, username=None):
        user = self.create_user(username=username or f'u_{role.lower()}', password='password', role=role,
                                tenant=tenant or self.tenant)
        if page_access is not None:
            user.page_access = page_access
            db.session.commit()
        # An address per sign-in: login is rate limited per address.
        self.sign_ins = getattr(self, 'sign_ins', 0) + 1
        login = self.client.post('/api/auth/login', json={'username': user.username, 'password': 'password'},
                                 environ_base={'REMOTE_ADDR': f'10.37.0.{self.sign_ins}'})
        self.assertEqual(login.status_code, 200, login.get_json())
        return user, login.get_json()


class MemberDashboardTestCase(_Sessions):

    def test_supervisors_farm_hands_and_vets_may_open_it(self):
        for role in (Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET, Role.FARMER):
            _, session = self._sign_in(role)
            self.assertIn('member_dashboard.view', session['capabilities'], role)

    def test_not_without_pages(self):
        _, customer = self._sign_in(Role.CUSTOMER)
        self.assertNotIn('member_dashboard.view', customer['capabilities'])
        _, no_pages = self._sign_in(Role.FARM_HAND, page_access=[], username='hand_without_pages')
        self.assertNotIn('member_dashboard.view', no_pages['capabilities'])
        _, granted = self._sign_in(Role.CUSTOMER, page_access=['production'], username='customer_with_a_page')
        self.assertIn('member_dashboard.view', granted['capabilities'])


class AssignableRolesTestCase(_Sessions):

    def test_the_session_says_which_roles_may_be_given(self):
        everyone = sorted(Role.assignable_tenant_member_roles())
        _, farmer = self._sign_in(Role.FARMER)
        self.assertEqual(farmer['assignable_roles'], everyone)
        _, farm_admin = self._sign_in(Role.FARM_ADMIN)
        # Agreed in Phase 1e: nobody may assign a role more powerful than their own. A FARM_ADMIN
        # lost FARMER (a farm administrator in a cooperative) as well as FARM_ADMIN.
        self.assertEqual(farm_admin['assignable_roles'],
                         [role for role in everyone if role not in (Role.FARM_ADMIN, Role.FARMER)])
        _, hand = self._sign_in(Role.FARM_HAND)
        self.assertEqual(hand['assignable_roles'], [])
        coop = make_tenant(name='Coop', tenant_type='cooperative')
        db.session.commit()
        _, member = self._sign_in(Role.FARMER, tenant=coop, username='coop_member')
        self.assertEqual(member['assignable_roles'], [])

    def test_the_invite_follows_the_same_rule(self):
        _, farm_admin = self._sign_in(Role.FARM_ADMIN)
        headers = {'Authorization': f"Bearer {farm_admin['access_token']}"}
        refused = self.client.post('/api/tenant/members/invite', headers=headers,
                                   json={'full_name': 'New Admin', 'phone_number': '0712345671', 'role': Role.FARM_ADMIN})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.get_json()['code'], 'MEMBER_ROLE_NOT_ASSIGNABLE')
        farmer = self.client.post('/api/tenant/members/invite', headers=headers,
                                  json={'full_name': 'New Farmer', 'phone_number': '0712345673', 'role': Role.FARMER})
        self.assertEqual(farmer.get_json()['fields'], {'role': 'not_assignable'})
        allowed = self.client.post('/api/tenant/members/invite', headers=headers,
                                   json={'full_name': 'New Hand', 'phone_number': '0712345672', 'role': Role.FARM_HAND})
        self.assertEqual(allowed.status_code, 201, allowed.get_json())


class AssignableStaffRolesTestCase(_Sessions):
    """BR-044: the roles this user may give a staff login, from the helper the staff onboarding and
    staff invite routes use; [] without staff.onboard."""

    STAFF = sorted({Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET})

    def _check(self, session):
        user = db.session.get(User, session['id'])
        expected = staff_roles_assignable_by(user) if 'staff.onboard' in session['capabilities'] else []
        self.assertEqual(session['assignable_staff_roles'], expected)
        # What the frontend derived until now: role_page_defaults without FARMER.
        self.assertEqual(session['assignable_staff_roles'],
                         sorted(role for role in session['role_page_defaults'] if role != Role.FARMER))

    def test_the_session_says_which_roles_a_staff_login_may_get(self):
        _, farmer = self._sign_in(Role.FARMER)
        self.assertEqual(farmer['assignable_staff_roles'], sorted([Role.FARM_ADMIN, *self.STAFF]))
        self._check(farmer)
        _, farm_admin = self._sign_in(Role.FARM_ADMIN)
        self.assertEqual(farm_admin['assignable_staff_roles'], self.STAFF)
        self._check(farm_admin)
        _, hand = self._sign_in(Role.FARM_HAND)
        self.assertEqual(hand['assignable_staff_roles'], [])
        self._check(hand)
        coop = make_tenant(name='Coop', tenant_type='cooperative')
        db.session.commit()
        _, member = self._sign_in(Role.FARMER, tenant=coop, username='coop_member')
        self.assertEqual((member['assignable_roles'], member['assignable_staff_roles']), ([], self.STAFF))
        self._check(member)

    def test_me_sends_the_same_list(self):
        _, farm_admin = self._sign_in(Role.FARM_ADMIN)
        me = self.client.get('/api/auth/me', headers={'Authorization': f"Bearer {farm_admin['access_token']}"})
        self.assertEqual(me.get_json()['assignable_staff_roles'], farm_admin['assignable_staff_roles'])


class RolePageDefaultsTestCase(_Sessions):
    """BR-041: the page keys, page implications and role defaults come from the backend's own
    constants; the frontend deletes its copies."""

    STAFF_LOGIN_ROLES = sorted({Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET})

    def _expected_defaults(self, roles):
        return {role: sorted(set(ROLE_DEFAULT_PAGE_ACCESS[role])) for role in roles}

    def test_the_session_sends_the_backend_constants(self):
        _, owner = self._sign_in(Role.FARMER)
        self.assertEqual(owner['page_keys'], list(PAGE_ACCESS))
        self.assertEqual(owner['page_implies'], {key: sorted(value) for key, value in PAGE_IMPLIES.items()})
        self.assertEqual(owner['page_implies'], {'feed': ['feeding']})
        self.assertEqual(owner['role_page_defaults'], self._expected_defaults(owner['assignable_roles']))

    def test_only_the_roles_this_user_may_assign(self):
        _, farm_admin = self._sign_in(Role.FARM_ADMIN)
        self.assertEqual(sorted(farm_admin['role_page_defaults']), self.STAFF_LOGIN_ROLES)
        _, hand = self._sign_in(Role.FARM_HAND)
        self.assertEqual(hand['role_page_defaults'], {})
        self.assertEqual(hand['page_keys'], list(PAGE_ACCESS))
        self.assertEqual(hand['page_implies'], {'feed': ['feeding']})

    def test_a_staff_onboarder_who_cannot_invite_members_gets_the_staff_defaults(self):
        coop = make_tenant(name='Coop', tenant_type='cooperative')
        db.session.commit()
        _, member = self._sign_in(Role.FARMER, tenant=coop, username='coop_member')
        self.assertEqual(member['assignable_roles'], [])
        self.assertIn('staff.onboard', member['capabilities'])
        self.assertEqual(member['role_page_defaults'], self._expected_defaults(self.STAFF_LOGIN_ROLES))

    def test_an_invite_without_page_access_stores_the_sent_default(self):
        _, owner = self._sign_in(Role.FARMER)
        response = self.client.post('/api/tenant/members/invite', headers={'Authorization': f"Bearer {owner['access_token']}"},
                                    json={'full_name': 'Jane Wanjiru', 'phone_number': '0712345681', 'role': Role.FARM_HAND})
        self.assertEqual(response.status_code, 201, response.get_json())
        member = db.session.get(User, response.get_json()['member']['id'])
        self.assertEqual(member.page_access, owner['role_page_defaults'][Role.FARM_HAND])


class PageAccessTestCase(_Sessions):

    def test_every_session_carries_a_page_access_list(self):
        for role in STAFF_ROLES:
            _, session = self._sign_in(role)
            me = self.client.get('/api/auth/me', headers={'Authorization': f"Bearer {session['access_token']}"}).get_json()
            self.assertIsInstance(session['page_access'], list, role)
            self.assertEqual(me['page_access'], session['page_access'], role)
        self.assertEqual(self._sign_in(Role.CUSTOMER, username='another_customer')[1]['page_access'], [])

    def test_an_unreadable_stored_value_fails_closed(self):
        _, clean = self._sign_in(Role.FARM_HAND, page_access=[], username='hand_clean')
        user = self.create_user(username='hand_corrupt', password='password', role=Role.FARM_HAND)
        user.page_access = ['production', 'no_such_page']
        db.session.commit()
        with self.assertLogs('app.services.page_access', 'WARNING') as logs:
            login = self.client.post('/api/auth/login', json={'username': 'hand_corrupt', 'password': 'password'},
                                     environ_base={'REMOTE_ADDR': '10.37.1.1'})
        self.assertEqual(login.status_code, 200, login.get_json())
        session = login.get_json()
        self.assertEqual(session['page_access'], [])
        self.assertEqual(session['capabilities'], clean['capabilities'])
        warnings = [record.getMessage() for record in logs.records]
        self.assertEqual(warnings, [f'Stored page_access of user {user.id} is unreadable; treated as no pages.'])
        refused = self.client.get('/api/production/yield', headers={'Authorization': f"Bearer {session['access_token']}"})
        self.assertEqual(refused.status_code, 403)

    def test_the_checklist_query_knows_every_page(self):
        checklist = (pathlib.Path(__file__).resolve().parent.parent / 'docs/production-checklist.md').read_text()
        section = checklist[checklist.index('## Phase 1d'):]
        listed = re.search(r"NOT IN \(('breeding'.*?)\)\)\)", section, re.S).group(1)
        self.assertEqual(set(re.findall(r"'([a-z_]+)'", listed)), set(PAGE_ACCESS))
