import unittest
from typing import Optional
from app import create_app, db
from config import TestConfig

from app.models.tenant import Tenant
from app.models.user import Role
from tests import database
from tests.factories import make_cow, make_farm, make_tenant, make_user


class BaseTestCase(unittest.TestCase):
    """A base test case: a fresh app, empty tables (tests/database.py), a default tenant and farm."""

    def setUp(self):
        self.app = create_app(TestConfig)
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()
        # unittest skips tearDown when setUp raises (here or in a subclass). Without this the
        # open session keeps its locks and the next test's TRUNCATE waits forever.
        self.addCleanup(self._release_database)
        database.start_test()

        self.tenant = make_tenant(name='Default Tenant')
        self.farm = make_farm(tenant=self.tenant, name='Default Farm')
        db.session.commit()
        self.tenant_id = self.tenant.id
        self.user_id = None

    def create_tenant(self, *, name='Tenant', tenant_type='single'):
        return make_tenant(name=name, tenant_type=tenant_type)

    def create_farm(self, *, tenant: Tenant, name='Farm'):
        return make_farm(tenant=tenant, name=name)

    def create_user(self, *, username: str, password: str, role: str, tenant: Optional[Tenant] = None, name: Optional[str] = None, email: Optional[str] = None, identifier: Optional[str] = None):
        user = make_user(
            tenant=tenant or self.tenant, username=username, password=password, role=role,
            name=name, email=email, identifier=identifier,
        )
        db.session.commit()
        return user

    def create_platform_admin(self, *, username: str = 'platform_admin', password: str = 'password',
                              phone_number: Optional[str] = None):
        """The one SUPER_ADMIN, in the platform tenant, created the only way the app allows."""
        from app.services.platform_account_service import NewSuperAdmin, PlatformAccountService

        user = PlatformAccountService.create_super_admin(NewSuperAdmin(
            username=username,
            identifier=f'{username}_id',
            name=username,
            password=password,
            phone_number=phone_number,
            email=f'{username}@example.com',
        ))
        db.session.commit()
        return user

    def platform_admin_session(self, *, username: str = 'platform_admin', password: str = 'password'):
        """Creates the super admin, signs in and completes 2FA enrolment.

        Returns (headers for the verified session, TOTP secret, recovery codes).
        """
        from app.services.totp_service import TotpService

        self.create_platform_admin(username=username, password=password)
        login = self.client.post('/api/auth/login', json={'username': username, 'password': password})
        self.assertEqual(login.status_code, 200)
        pending = {'Authorization': f"Bearer {login.get_json()['access_token']}"}
        enrolment = self.client.post('/api/auth/mfa/enrollment', headers=pending)
        self.assertEqual(enrolment.status_code, 200)
        secret = enrolment.get_json()['secret']
        code = TotpService.code_at(secret, TotpService.current_step())
        confirmed = self.client.post('/api/auth/mfa/enrollment/confirm', json={'code': code}, headers=pending)
        self.assertEqual(confirmed.status_code, 200, confirmed.get_json())
        body = confirmed.get_json()
        return {'Authorization': f"Bearer {body['access_token']}"}, secret, body['recovery_codes']

    def create_cow(self, *, tenant: Optional[Tenant] = None, tag_number: str = 'COW-001', **fields):
        cow = make_cow(tenant=tenant or self.tenant, tag_number=tag_number, **fields)
        db.session.commit()
        return cow

    def anonymous_client(self):
        """A client with no session cookie: for checking that a route needs authentication."""
        return self.app.test_client()

    def get_auth_headers(self, role: str = Role.FARMER):
        """Creates a user with this role, signs in, and returns header auth; the user is self.auth_user."""
        username = f'test_{role.lower()}'
        password = 'password'
        self.auth_user = self.create_user(username=username, password=password, role=role)
        response = self.client.post(
            '/api/auth/login',
            json={'username': username, 'password': password},
        )
        self.assertEqual(response.status_code, 200)
        return {'Authorization': f"Bearer {response.get_json()['access_token']}"}

    def tearDown(self):
        database.finish_test()
        self.app_context.pop()
        self._database_released = True

    def _release_database(self):
        if getattr(self, '_database_released', False):
            return
        database.finish_test()
        self.app_context.pop()
