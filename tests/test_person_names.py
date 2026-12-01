"""BR-033: a person's name is never a phone number.

Shown names are null when a person has no real name (the app words that from the role); every
path that sets a name refuses a missing one (NAME_REQUIRED) or a phone number (NAME_IS_PHONE).
"""
import pathlib
import re
import unittest
from datetime import date

from flask_jwt_extended import decode_token
from sqlalchemy import text

from app import db
from app.models.hr import Employee
from app.models.user import Role
from app.utils.person_name import PHONE_LIKE_SQL, looks_like_phone, person_name
from tests.base import BaseTestCase
from tests.factories import make_milk_log

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PHONE = '+254 722 263 584'
SAMPLES = ['+254 722 263 584', '0722263584', '254722263584', '(0722) 263-584', '0722 263', 'Wanjiru Kamau',
           'Agent 007', '  ', '', 'Mama Njeri 2', '123456789', '12345678']


class RuleTestCase(unittest.TestCase):

    def test_what_counts_as_a_phone_number(self):
        self.assertTrue(all(looks_like_phone(v) for v in ['+254 722 263 584', '0722263584', '(0722) 263-584', '123456789']))
        self.assertFalse(any(looks_like_phone(v) for v in ['0722 263', 'Wanjiru Kamau', 'Agent 007', '', '12345678']))

    def test_person_name_is_none_without_a_real_name(self):
        self.assertEqual([person_name(v) for v in (' Wanjiru ', PHONE, '  ', None)], ['Wanjiru', None, None, None])


class SqlRuleTestCase(BaseTestCase):

    def test_the_checklist_sql_counts_by_the_same_rule(self):
        values = ', '.join(f"(:v{i})" for i in range(len(SAMPLES)))
        sql = f"SELECT v, {PHONE_LIKE_SQL.format(column='v')} FROM (VALUES {values}) AS s(v)"
        rows = db.session.execute(text(sql), {f'v{i}': v for i, v in enumerate(SAMPLES)}).all()
        self.assertEqual({v: bool(flag) for v, flag in rows}, {v: looks_like_phone(v) for v in SAMPLES})
        checklist = (REPO_ROOT / 'docs/production-checklist.md').read_text()
        for column in ('u.name', 'e.full_name'):
            self.assertIn(PHONE_LIKE_SQL.format(column=column), checklist)


class RegistrationTestCase(BaseTestCase):
    BODY = {'farm_name': 'Green Farm', 'phone_number': '0712345678', 'password': 'Maziwa2026x'}

    def _register(self, ip, **body):
        # A client address per request: registration is rate limited per address.
        return self.client.post('/api/auth/register', json={**self.BODY, **body}, environ_base={'REMOTE_ADDR': ip})

    def _refused(self, response, code, fields):
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['fields']), (400, code, fields), body)

    def test_register_requires_a_real_name(self):
        self._refused(self._register('10.1.0.1'), 'NAME_REQUIRED', {'full_name': 'required'})
        self._refused(self._register('10.1.0.2', full_name=PHONE), 'NAME_IS_PHONE', {'full_name': 'is_phone'})
        self._refused(self._register('10.1.0.3', name='0712345678'), 'NAME_IS_PHONE', {'name': 'is_phone'})

    def test_register_stores_the_name(self):
        response = self._register('10.1.0.4', full_name=' Jane Wanjiru ')
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.get_json()['name'], 'Jane Wanjiru')
        self.assertFalse(response.get_json()['account_flags']['name_required'])

    def test_member_invite_and_staff_registration_refuse_a_phone_number(self):
        headers = self.get_auth_headers(Role.FARMER)
        invite = self.client.post('/api/tenant/members/invite', headers=headers,
                                  json={'full_name': PHONE, 'phone_number': '0712345670', 'role': Role.FARM_HAND})
        self._refused(invite, 'NAME_IS_PHONE', {'full_name': 'is_phone'})
        missing = self.client.post('/api/tenant/members/invite', headers=headers,
                                   json={'phone_number': '0712345670', 'role': Role.FARM_HAND})
        self._refused(missing, 'NAME_REQUIRED', {'full_name': 'required'})
        staff = self.client.post('/api/hr/staff', headers=headers,
                                 json={'full_name': '0712 345 671', 'hire_date': '2026-01-05', 'base_salary': 15000})
        self._refused(staff, 'NAME_IS_PHONE', {'full_name': 'is_phone'})


class ExistingAccountTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.auth_user.name = self.auth_user.phone_number = '+254722263584'
        db.session.commit()

    def test_me_sends_null_and_asks_for_a_name_until_one_is_set(self):
        me = self.client.get('/api/auth/me', headers=self.headers).get_json()
        self.assertIsNone(me['name'])
        self.assertTrue(me['account_flags']['name_required'])

        refused = self.client.patch('/api/auth/me', headers=self.headers, json={'name': '0722 263 584'})
        self.assertEqual((refused.status_code, refused.get_json()['code']), (400, 'NAME_IS_PHONE'))
        empty = self.client.patch('/api/auth/me', headers=self.headers, json={'name': ' '})
        self.assertEqual((empty.status_code, empty.get_json()['fields']), (400, {'name': 'required'}))

        saved = self.client.patch('/api/auth/me', headers=self.headers, json={'name': 'Wanjiru Kamau'})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(saved.get_json()['name'], 'Wanjiru Kamau')
        self.assertFalse(saved.get_json()['account_flags']['name_required'])
        self.assertFalse(self.client.get('/api/auth/me', headers=self.headers).get_json()['account_flags']['name_required'])

    def test_the_session_payload_and_token_carry_no_phone_as_name(self):
        login = self.client.post('/api/auth/login', json={'username': self.auth_user.username, 'password': 'password'})
        body = login.get_json()
        self.assertIsNone(body['name'])
        self.assertTrue(body['account_flags']['name_required'])
        self.assertIsNone(decode_token(body['access_token'])['name'])


class ProductionResponsesTestCase(BaseTestCase):
    """No milk or production response carries a phone number, for a role that only views them."""

    def test_production_lists_carry_no_phone_number(self):
        owner = self.create_user(username='254722263584', password='password', role=Role.FARMER, name=PHONE)
        owner.phone_number = '+254722263584'
        milker = Employee(tenant_id=self.tenant.id, full_name='0733 444 555', phone_number='+254733444555',
                          hire_date=date(2026, 1, 1), base_salary=1)
        db.session.add(milker)
        db.session.flush()
        cow = self.create_cow(tag_number='SF-009')
        make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=6, recorded_by=owner.id,
                      milker_employee_id=milker.id)
        make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=5, session_name='Evening', recorded_by=owner.id)
        db.session.commit()

        headers = self.get_auth_headers(Role.FARM_HAND)
        checked = []
        for path in ('/api/production/yield', '/api/production/yield/daily', '/api/production/milkers',
                     '/api/production/group-totals', '/api/production/summary', '/api/production/milk-drop-alerts',
                     f'/api/production/history/{cow.id}', '/api/production/milk-dispositions'):
            response = self.client.get(path, headers=headers)
            if response.status_code != 200:
                continue
            checked.append(path)
            digits = re.sub(r'\D', '', response.get_data(as_text=True))
            for number in ('722263584', '733444555'):
                self.assertNotIn(number, digits, path)
        self.assertIn('/api/production/yield', checked)
        self.assertIn('/api/production/milkers', checked)
        self.assertIn('/api/production/yield/daily', checked)

        rows = self.client.get('/api/production/yield', headers=headers).get_json()['items']
        self.assertEqual({(r['milker_name'], r['recorded_by_name']) for r in rows}, {(None, None)})
