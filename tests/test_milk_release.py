"""milk.release: only farm administrators (FARMER, FARM_ADMIN, ADMIN) and vets may lock or release
a cow's milk. Page access no longer grants it, and the medical page gate still applies on top.
GET /api/auth/me must report the same answer the route gives, in every case.
"""
from flask_jwt_extended import create_access_token

from app import db
from app.models.livestock import Cow
from app.models.user import Role
from app.services.page_access import PAGE_IMPLIES, ROLE_DEFAULT_PAGE_ACCESS
from app.utils.jwt_payload import public_tenant_id
from tests.base import BaseTestCase
from tests.factories import make_tenant

PATHS = ('/api/clinical/cows/{id}/hardlock', '/api/clinical/livestock/{id}/hardlock')
DEFAULT, GRANT_MEDICAL, REMOVE_MEDICAL = 'default', 'grant_medical', 'remove_medical'


class MilkReleaseTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.client = self.app.test_client(use_cookies=False)

    def _user(self, role, pages=DEFAULT, tenant=None):
        tenant = tenant or self.tenant
        user = self.create_user(username=f'u_{role.lower()}_{pages}_{tenant.id}', password='password', role=role,
                                tenant=tenant)
        defaults = set(ROLE_DEFAULT_PAGE_ACCESS.get(role, []))
        if pages == GRANT_MEDICAL:
            user.page_access = sorted(defaults | {'medical'})
        elif pages == REMOVE_MEDICAL:
            implying = {'medical'} | {page for page, implied in PAGE_IMPLIES.items() if 'medical' in implied}
            user.page_access = sorted(defaults - implying)
        db.session.commit()
        return user

    def _headers(self, user):
        token = create_access_token(identity=str(user.id), additional_claims={
            'tenant_id': public_tenant_id(user.tenant_id), 'token_version': user.token_version or 0})
        return {'Authorization': f'Bearer {token}'}

    def _assert_release(self, role, *, allowed, pages=DEFAULT, tenant=None):
        """Both paths and /me give the same answer; an allowed user really releases the milk."""
        user = self._user(role, pages, tenant)
        headers = self._headers(user)
        cow = self.create_cow(tenant=tenant or self.tenant, tag_number=f'REL-{user.id}', is_hardlocked=True)
        me = self.client.get('/api/auth/me', headers=headers)
        self.assertEqual(me.status_code, 200, me.get_json())
        self.assertEqual('milk.release' in me.get_json()['capabilities'], allowed, (role, pages, 'capabilities'))
        for path in PATHS:
            response = self.client.put(path.format(id=cow.id), headers=headers, json={'is_locked': False})
            if allowed:
                self.assertEqual(response.status_code, 200, (role, pages, path, response.get_json()))
                db.session.expire_all()
                self.assertFalse(db.session.get(Cow, cow.id).is_hardlocked)
                db.session.get(Cow, cow.id).is_hardlocked = True
                db.session.commit()
            else:
                self.assertEqual((response.status_code, response.get_json()['code']), (403, 'FORBIDDEN'),
                                 (role, pages, path))
                db.session.expire_all()
                self.assertTrue(db.session.get(Cow, cow.id).is_hardlocked)

    # -- allowed, with default page access ------------------------------------------------------

    def test_farmer_may_release(self):
        self._assert_release(Role.FARMER, allowed=True)

    def test_cooperative_farmer_may_release_in_the_cooperative(self):
        self._assert_release(Role.FARMER, allowed=True, tenant=make_tenant(name='Coop', tenant_type='cooperative'))

    def test_farm_admin_may_release(self):
        self._assert_release(Role.FARM_ADMIN, allowed=True)

    def test_admin_may_release(self):
        self._assert_release(Role.ADMIN, allowed=True)

    def test_vet_may_release(self):
        self._assert_release(Role.VET, allowed=True)

    # -- refused, with default page access ------------------------------------------------------

    def test_farm_manager_may_not_release(self):
        self._assert_release(Role.FARM_MANAGER, allowed=False)

    def test_farm_supervisor_may_not_release(self):
        self._assert_release(Role.FARM_SUPERVISOR, allowed=False)

    def test_farm_hand_may_not_release(self):
        self._assert_release(Role.FARM_HAND, allowed=False)

    def test_customer_may_not_release(self):
        self._assert_release(Role.CUSTOMER, allowed=False)

    # -- page access does not grant it, and its gate still applies ------------------------------

    def test_farm_hand_granted_medical_may_not_release(self):
        self._assert_release(Role.FARM_HAND, allowed=False, pages=GRANT_MEDICAL)

    def test_customer_granted_medical_may_not_release(self):
        self._assert_release(Role.CUSTOMER, allowed=False, pages=GRANT_MEDICAL)

    def test_farmer_without_medical_may_not_release(self):
        self._assert_release(Role.FARMER, allowed=False, pages=REMOVE_MEDICAL)
