"""The one tenant resolver (app/utils/context.py) and the shared parsing helpers."""
import ast
import pathlib
import unittest
from datetime import date
from decimal import Decimal, InvalidOperation

from flask_jwt_extended import create_access_token
from sqlalchemy.exc import IntegrityError
from werkzeug.datastructures import MultiDict

from app import db
from app.models.livestock import Cow
from app.models.user import Role
from app.repositories.cow_repo import CowRepository
from app.repositories.customer_repo import CustomerRepository
from app.utils.context import TenantScopeRequired, parse_tenant_claim
from app.utils.datetimes import parse_iso_date
from app.utils.jwt_payload import public_tenant_id
from app.utils.numbers import to_decimal
from app.utils.pagination import page_params
from tests.base import BaseTestCase
from tests.factories import make_cow, make_tenant

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# One route from each blueprint that used to have its own resolver.
SAMPLE_ROUTES = [
    '/api/v1/genetics/traits',  # genetics
    '/api/finance/customers',  # finance (utils.context)
    '/api/hr/staff',  # hr
    '/api/v1/dashboard/summary',  # dashboard (header check, 403 on missing)
    '/api/production/yield',  # operations (accepted bare / numeric claims)
    '/api/veterinary/hardlocks/active',  # clinical
]


class ParseTenantClaimTestCase(unittest.TestCase):

    def test_only_the_issued_form_is_accepted(self):
        self.assertEqual(parse_tenant_claim('tenant_5'), 5)
        self.assertEqual(parse_tenant_claim('tenant_120'), 120)
        for value in ('5', 5, 5.0, 'tenant_0', 'tenant_-1', 'tenant_05', ' tenant_5', 'tenant_5 ', 'tenant_abc',
                      'farm_5', '', None):
            self.assertIsNone(parse_tenant_claim(value), value)


class TenantResolverTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username='owner', password='password', role=Role.FARMER)

    def _headers(self, **claims):
        token = create_access_token(identity=str(self.user.id), additional_claims={'role': self.user.role, **claims})
        return {'Authorization': f'Bearer {token}'}

    def _assert_401(self, headers, reason):
        for path in SAMPLE_ROUTES:
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 401, (path, response.get_json()))
            self.assertEqual(response.get_json(), {
                'code': 'UNAUTHENTICATED', 'error': 'Missing or invalid tenant in token.',
                'details': {'reason': reason},
            }, path)

    def test_missing_tenant(self):
        self._assert_401(self._headers(), 'tenant_missing')

    def test_malformed_or_bare_tenant(self):
        for claim in (str(self.tenant.id), self.tenant.id, 'tenant_x', 'tenant_0'):
            self._assert_401(self._headers(tenant_id=claim), 'tenant_invalid')

    def test_token_for_a_tenant_the_user_no_longer_belongs_to(self):
        other = make_tenant(name='Other Farm')
        db.session.commit()
        self._assert_401(self._headers(tenant_id=public_tenant_id(other.id)), 'tenant_changed')
        # Moved after the token was issued: the live database row decides.
        headers = self._headers(tenant_id=public_tenant_id(self.tenant.id))
        self.user.tenant_id = other.id
        db.session.commit()
        self._assert_401(headers, 'tenant_changed')

    def test_valid_token_passes(self):
        headers = self.get_auth_headers(Role.FARMER)
        for path in SAMPLE_ROUTES:
            self.assertNotIn(self.client.get(path, headers=headers).status_code, (400, 401, 403), path)


class TenantHeaderTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)

    def test_mismatched_header_is_forbidden_on_every_route(self):
        other = make_tenant(name='Other Farm')
        db.session.commit()
        for value in (public_tenant_id(other.id), str(other.id)):
            for path in SAMPLE_ROUTES:
                response = self.client.get(path, headers={**self.headers, 'X-Tenant-ID': value})
                self.assertEqual(response.status_code, 403, path)
                self.assertEqual(response.get_json(), {'code': 'FORBIDDEN', 'error': 'Tenant context mismatch.',
                                                       'details': {'reason': 'tenant_mismatch'}})

    def test_a_body_naming_another_tenant_has_the_same_reason(self):
        other = make_tenant(name='Other Farm')
        db.session.commit()
        response = self.client.post('/api/v1/tasks/1/complete', headers=self.headers,
                                    json={'tenant_id': other.id, 'user_id': self.auth_user.id})
        self.assertEqual((response.status_code, response.get_json()['details']), (403, {'reason': 'tenant_mismatch'}))

    def test_matching_header_is_fine_and_garbage_is_rejected(self):
        for value in (public_tenant_id(self.tenant.id), str(self.tenant.id)):
            response = self.client.get('/api/finance/customers', headers={**self.headers, 'X-Tenant-ID': value})
            self.assertEqual(response.status_code, 200, value)
        response = self.client.get('/api/finance/customers', headers={**self.headers, 'X-Tenant-ID': 'tenant_x'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['error'], 'Invalid X-Tenant-ID header.')

    def test_header_is_ignored_without_a_session(self):
        response = self.anonymous_client().get('/health', headers={'X-Tenant-ID': 'tenant_999'})
        self.assertEqual(response.status_code, 200)


class RepositoriesRequireATenantTestCase(BaseTestCase):

    def test_no_unscoped_lookups(self):
        make_cow(tenant=make_tenant(name='Other Farm'), tag_number='SHARED-1')
        db.session.commit()
        with self.assertRaises(TenantScopeRequired):
            CowRepository.get_by_tag('SHARED-1')
        with self.assertRaises(TenantScopeRequired):
            CustomerRepository.get_by_phone('254712345678')
        self.assertIsNone(CowRepository.get_by_tag('SHARED-1', tenant_id=self.tenant.id))

    def test_a_cow_without_a_tenant_is_never_given_a_guessed_one(self):
        db.session.add(Cow(tag_number='ORPHAN', date_of_birth=date(2022, 1, 1)))
        with self.assertRaises(IntegrityError):
            db.session.flush()
        db.session.rollback()


class SharedHelpersTestCase(unittest.TestCase):

    def test_to_decimal(self):
        self.assertEqual(to_decimal(None), Decimal('0'))
        self.assertEqual(to_decimal('12.50'), Decimal('12.50'))
        self.assertEqual(to_decimal(3), Decimal('3'))
        self.assertEqual(to_decimal(0.1), Decimal('0.1'))
        with self.assertRaises(InvalidOperation):
            to_decimal('abc')
        self.assertEqual(to_decimal('abc', default=Decimal('0')), Decimal('0'))
        self.assertEqual(to_decimal('', default=Decimal('0')), Decimal('0'))

    def test_page_params(self):
        self.assertEqual(page_params(MultiDict()), (1, 20))
        self.assertEqual(page_params(MultiDict({'page': '3', 'per_page': '50'})), (3, 50))
        self.assertEqual(page_params(MultiDict({'page': '0', 'per_page': '999'})), (1, 200))
        self.assertEqual(page_params(MultiDict({'page': 'x', 'per_page': 'y'})), (1, 20))

    def test_parse_iso_date(self):
        self.assertIsNone(parse_iso_date(''))
        self.assertEqual(parse_iso_date('2026-11-25'), date(2026, 11, 25))
        with self.assertRaises(ValueError):
            parse_iso_date('2026-11-25T08:30')
        self.assertEqual(parse_iso_date('2026-11-25T08:30', allow_time=True), date(2026, 11, 25))
        with self.assertRaises(ValueError):
            parse_iso_date('25/11/2026', allow_time=True)


class NoCopiesTestCase(unittest.TestCase):

    COPY_NAMES = {'_get_tenant_id_from_claims', '_tenant_id', '_get_current_tenant_id', '_resolve_tenant_id',
                  'get_tenant_id_from_context', '_parse_tenant_pk', '_parse_public_or_int', '_parse_tenant_header',
                  '_pagination_params', '_to_decimal', '_decimal'}

    def test_helpers_are_defined_once(self):
        found = []
        for path in sorted((REPO_ROOT / 'app').rglob('*.py')):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.FunctionDef) and node.name in self.COPY_NAMES:
                    found.append(f'{path.relative_to(REPO_ROOT)}:{node.lineno} {node.name}')
        self.assertEqual(found, [], 'Use app/utils/context.py, numbers.py, pagination.py or datetimes.py')

    def test_only_the_resolver_parses_the_tenant_claim(self):
        # Reading the claim for display (/me, tenant profile) or as the rate-limit key (g.tenant_id,
        # set by the middleware) is fine; scoping data by it is the resolver's job.
        allowed = {'app/utils/context.py', 'app/api/auth.py', 'app/api/tenant.py', 'app/middleware.py'}
        found = []
        for path in sorted((REPO_ROOT / 'app').rglob('*.py')):
            rel = str(path.relative_to(REPO_ROOT))
            if rel in allowed:
                continue
            source = path.read_text()
            for node in ast.walk(ast.parse(source)):
                if (isinstance(node, ast.Call) and getattr(node.func, 'attr', None) == 'get' and node.args
                        and getattr(node.args[0], 'value', None) == 'tenant_id'
                        and getattr(node.func.value, 'id', None) == 'claims'):
                    found.append(f'{rel}:{node.lineno}')
        self.assertEqual(found, [])
