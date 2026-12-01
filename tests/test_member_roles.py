"""BR-043: a member or staff login always gets a role the inviter may assign. A CSV row without a
role is refused unless the request sends an assignable ``default_role``; there is no FARMER
default (in a cooperative FARMER counts as a farm administrator). The single invite and staff
onboarding follow the same rule, and every CSV import is audited by ids."""
import io
from datetime import date

from app import db
from app.models.audit import AuditLog
from app.models.hr import Employee
from app.models.user import Role, User
from tests.base import BaseTestCase


class MemberRolesTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.client = self.app.test_client(use_cookies=False)

    def _headers(self, role, username):
        user = self.create_user(username=username, password='password', role=role)
        self.sign_ins = getattr(self, 'sign_ins', 0) + 1
        login = self.client.post('/api/auth/login', json={'username': username, 'password': 'password'},
                                 environ_base={'REMOTE_ADDR': f'10.43.0.{self.sign_ins}'})
        self.assertEqual(login.status_code, 200, login.get_json())
        return user, {'Authorization': f"Bearer {login.get_json()['access_token']}"}

    def _import(self, headers, csv_text, **form):
        return self.client.post('/api/tenant/members/import', headers=headers, content_type='multipart/form-data',
                                data={'file': (io.BytesIO(csv_text.encode()), 'members.csv'), **form})

    def test_a_row_without_a_role_is_refused(self):
        _, headers = self._headers(Role.FARMER, 'owner')
        response = self._import(headers, 'full_name,phone_number,role\nJane Wanjiru,0712400001,\n')
        self.assertEqual(response.status_code, 207, response.get_json())
        body = response.get_json()
        self.assertEqual(body['created_count'], 0)
        self.assertEqual(body['errors'], [{'row': 2, 'code': 'MEMBER_ROLE_REQUIRED', 'error': 'role is required.',
                                           'fields': {'role': 'required'}}])
        self.assertIsNone(User.query.filter_by(phone_number='+254712400001').first())

    def test_a_valid_default_role_fills_blank_rows_only(self):
        _, headers = self._headers(Role.FARMER, 'owner')
        response = self._import(headers, 'full_name,phone_number,role\nJane Wanjiru,0712400002,\n'
                                         'John Kamau,0712400003,FARM_MANAGER\n', default_role='farm_hand')
        self.assertEqual(response.status_code, 201, response.get_json())
        roles = {member['name']: member['role'] for member in response.get_json()['members']}
        self.assertEqual(roles, {'Jane Wanjiru': Role.FARM_HAND, 'John Kamau': Role.FARM_MANAGER})

    def test_a_default_role_the_inviter_may_not_assign_refuses_the_request(self):
        _, headers = self._headers(Role.FARM_ADMIN, 'farm_admin')
        for default_role in (Role.FARM_ADMIN, Role.FARMER, 'BOSS'):
            response = self._import(headers, 'full_name,phone_number\nJane Wanjiru,0712400004\n',
                                    default_role=default_role)
            self.assertEqual(response.status_code, 400, default_role)
            body = response.get_json()
            self.assertEqual(body['code'], 'MEMBER_ROLE_NOT_ASSIGNABLE')
            self.assertEqual(body['fields'], {'default_role': 'not_assignable'})
            self.assertNotIn(Role.FARM_ADMIN, body['details']['assignable_roles'])
        self.assertIsNone(User.query.filter_by(phone_number='+254712400004').first())

    def test_a_farm_admin_cannot_make_admins_by_csv(self):
        _, headers = self._headers(Role.FARM_ADMIN, 'farm_admin')
        response = self._import(headers, 'full_name,phone_number,role\nJane Wanjiru,0712400005,FARM_ADMIN\n'
                                         'John Kamau,0712400006,FARMER\nMary Njeri,0712400007,FARM_HAND\n')
        self.assertEqual(response.status_code, 207, response.get_json())
        body = response.get_json()
        self.assertEqual([member['role'] for member in body['members']], [Role.FARM_HAND])
        self.assertEqual([(error['row'], error['code'], error['fields']) for error in body['errors']],
                         [(2, 'MEMBER_ROLE_NOT_ASSIGNABLE', {'role': 'not_assignable'}),
                          (3, 'MEMBER_ROLE_NOT_ASSIGNABLE', {'role': 'not_assignable'})])

    def test_every_row_error_has_a_code(self):
        _, headers = self._headers(Role.FARMER, 'owner')
        response = self._import(headers, 'full_name,phone_number,role\n,0712400008,FARM_HAND\n'
                                         'Jane Wanjiru,not-a-phone,FARM_HAND\n')
        errors = response.get_json()['errors']
        self.assertEqual([(error['code'], error['fields']) for error in errors],
                         [('VALIDATION_ERROR', {'full_name': 'required'}),
                          ('VALIDATION_ERROR', {'phone_number': 'invalid'})])

    def test_an_import_is_audited_by_ids_only(self):
        inviter, headers = self._headers(Role.FARMER, 'owner')
        response = self._import(headers, 'full_name,phone_number,role\nJane Wanjiru,0712400009,FARM_HAND\n')
        member_id = response.get_json()['members'][0]['id']
        entry = AuditLog.query.filter_by(action='MEMBERS_IMPORTED').one()
        self.assertEqual((entry.user_id, entry.entity_type, entry.entity_id), (inviter.id, 'Tenant', inviter.tenant_id))
        self.assertEqual(entry.new_value, str({'member_ids': [member_id]}))
        self.assertIsNone(entry.ip_address)
        self.assertNotIn('Jane', entry.new_value + entry.old_value)

    def test_the_single_invite_needs_a_role_too(self):
        _, headers = self._headers(Role.FARMER, 'owner')
        response = self.client.post('/api/tenant/members/invite', headers=headers,
                                    json={'full_name': 'Jane Wanjiru', 'phone_number': '0712400010'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual((response.get_json()['code'], response.get_json()['fields']),
                         ('MEMBER_ROLE_REQUIRED', {'role': 'required'}))

    def test_staff_onboarding_follows_the_same_rule(self):
        _, headers = self._headers(Role.FARM_ADMIN, 'farm_admin')
        employee = Employee(tenant_id=self.tenant.id, full_name='Jane Wanjiru', phone_number='0712400011',
                            hire_date=date(2026, 9, 1), base_salary=10000)
        db.session.add(employee)
        db.session.commit()
        for path in ('/api/onboarding/invite', f'/api/hr/staff/{employee.id}/account-invite'):
            refused = self.client.post(path, headers=headers,
                                       json={'employee_id': f'staff_{employee.id}', 'role': Role.FARM_ADMIN})
            self.assertEqual(refused.status_code, 400, (path, refused.get_json()))
            self.assertEqual(refused.get_json()['code'], 'MEMBER_ROLE_NOT_ASSIGNABLE', path)
            missing = self.client.post(path, headers=headers, json={'employee_id': f'staff_{employee.id}'})
            self.assertEqual(missing.get_json()['code'], 'MEMBER_ROLE_REQUIRED', path)
        allowed = self.client.post('/api/onboarding/invite', headers=headers,
                                   json={'employee_id': f'staff_{employee.id}', 'role': Role.FARM_MANAGER})
        self.assertIn(allowed.status_code, (200, 201), allowed.get_json())
