"""Who may undo a calving: the farm owner, and the people the owner gives it to."""
from __future__ import annotations

import json

from flask_jwt_extended import create_access_token

from app import db
from app.models.audit import AuditLog
from app.models.hr import Employee
from app.models.livestock import Cow
from app.models.user import Role
from app.services.page_access import PAGE_ACCESS
from app.utils.jwt_payload import public_tenant_id
from tests.factories import bearer, make_tenant
from tests.test_calving_undo import CalvingUndoTestCase

OTHER_ROLES = (Role.ADMIN, Role.FARM_ADMIN, Role.FARM_MANAGER, Role.FARM_HAND, Role.VET)


class CalvingUndoAccessTests(CalvingUndoTestCase):
    def setUp(self):
        super().setUp()
        self.calving = self.calve()
        self.client = self.app.test_client(use_cookies=False)

    def staff(self, role, username=None, tenant=None):
        """``(employee id, headers)`` of a staff member with their own login."""
        username = username or f'staff_{role.lower()}'
        user = self.create_user(username=username, password='password', role=role, tenant=tenant)
        employee = Employee(tenant_id=user.tenant_id, user_id=user.id, full_name=username, hire_date=self.today, base_salary=0)
        db.session.add(employee)
        db.session.commit()
        return employee.id, self.session(user)

    def session(self, user, role=None):
        return bearer(create_access_token(identity=str(user.id), additional_claims={
            'tenant_id': public_tenant_id(user.tenant_id), 'token_version': 0, 'role': role or user.role}))

    def set_access(self, staff_id, headers=None, **body):
        return self.client.patch(f'/api/hr/staff/{staff_id}/page-access', headers=headers or self.headers, json=body)

    def may_undo(self, headers):
        """What the timeline, /me and the route say; they must agree. The route finds no calving 999."""
        shown = self.details(self.calving, headers=headers)['can_undo']
        listed = 'herd.calving.undo' in self.client.get('/api/auth/me', headers=headers).get_json()['capabilities']
        status = self.undo(999, headers=headers).status_code
        self.assertIn((shown, listed, status), ((True, True, 404), (False, False, 403)))
        return shown

    def test_only_the_owner_until_the_owner_allows_it_and_not_once_it_is_removed(self):
        self.assertTrue(self.may_undo(self.headers))
        for role in OTHER_ROLES:
            with self.subTest(role=role):
                staff_id, headers = self.staff(role)
                self.assertFalse(self.may_undo(headers))
                given = self.set_access(staff_id, can_undo_calvings=True)
                self.assertEqual((given.status_code, given.get_json()['can_undo_calvings']), (200, True))
                self.assertTrue(self.may_undo(headers))  # the same session
                removed = self.set_access(staff_id, can_undo_calvings=False)
                self.assertEqual((removed.status_code, removed.get_json()['can_undo_calvings']), (200, False))
                self.assertFalse(self.may_undo(headers))

    def test_someone_it_was_given_to_can_undo(self):
        staff_id, headers = self.staff(Role.VET)
        self.set_access(staff_id, can_undo_calvings=True)
        self.assertEqual(self.undo(self.calving, headers=headers).status_code, 200)

    def test_archiving_an_animal_stays_as_it_was(self):
        for role in OTHER_ROLES:
            _, headers = self.staff(role)
            animal = self.cow(f'OLD-{role[:9]}')
            response = self.client.delete(f'/api/animals/{animal.id}', headers=headers)
            self.assertEqual(response.status_code, 200, (role, response.get_json()))
            self.assertFalse(db.session.get(Cow, animal.id, populate_existing=True).is_active)

    def test_nobody_but_the_owner_can_give_or_remove_it(self):
        hand_id, hand_headers = self.staff(Role.FARM_HAND)
        for role in OTHER_ROLES:
            staff_id, headers = self.staff(role, username=f'registry_{role.lower()}')
            self.set_access(staff_id, page_access=sorted(PAGE_ACCESS))  # the Staff Registry included
            for target in (staff_id, hand_id):
                with self.subTest(role=role, target=target):
                    self.assertEqual(self.set_access(target, headers, can_undo_calvings=True).status_code, 403)
            for path in (f'/api/hr/staff/{staff_id}', f'/api/hr/staff/{hand_id}'):
                self.client.patch(path, headers=headers, json={'can_undo_calvings': True})
            self.assertFalse(self.may_undo(headers))
            rows = self.client.get('/api/hr/staff', headers=headers).get_json()
            self.assertEqual({row['can_change_undo_access'] for row in rows}, {False})
        self.assertFalse(self.may_undo(hand_headers))

    def test_an_old_session_of_a_former_owner_cannot_give_it(self):
        staff_id, _ = self.staff(Role.FARM_ADMIN)
        user = db.session.get(Employee, staff_id).user
        response = self.set_access(staff_id, self.session(user, role=Role.FARMER), can_undo_calvings=True)
        self.assertEqual((response.status_code, response.get_json()['error']),
                         (403, 'Only the farm owner can change who may undo a calving.'))

    def test_the_staff_registry_says_who_has_it_and_whether_the_owner_may_change_it(self):
        hand_id, _ = self.staff(Role.FARM_HAND)
        co_owner_id, _ = self.staff(Role.FARMER)
        no_login = Employee(tenant_id=self.tenant_id, full_name='No Login', hire_date=self.today, base_salary=0)
        db.session.add(no_login)
        db.session.commit()
        self.set_access(hand_id, can_undo_calvings=True)
        rows = {row['id']: (row['can_undo_calvings'], row['can_change_undo_access'])
                for row in self.client.get('/api/hr/staff', headers=self.headers).get_json()}
        self.assertEqual(rows, {hand_id: (True, True), co_owner_id: (True, False), no_login.id: (False, False)})
        one = self.client.get(f'/api/hr/staff/{hand_id}', headers=self.headers).get_json()
        self.assertEqual((one['can_undo_calvings'], one['can_change_undo_access']), (True, True))

    def test_who_changed_it_and_when_is_recorded(self):
        hand_id, _ = self.staff(Role.FARM_HAND)
        user_id = db.session.get(Employee, hand_id).user_id
        for value in (True, True, False):  # saving what it already is changes nothing
            self.assertEqual(self.set_access(hand_id, can_undo_calvings=value).status_code, 200)
        rows = AuditLog.query.filter_by(action='STAFF_CALVING_UNDO_ACCESS').order_by(AuditLog.id).all()
        self.assertEqual([(r.entity_type, r.entity_id, json.loads(r.new_value)) for r in rows],
                         [('User', user_id, {'can_undo_calvings': True}), ('User', user_id, {'can_undo_calvings': False})])
        owner_id = self.client.get('/api/auth/me', headers=self.headers).get_json()['id']
        self.assertTrue(all(str(r.user_id) == str(owner_id).split('_')[-1] and r.timestamp for r in rows))

    def test_page_access_and_this_permission_are_separate(self):
        hand_id, _ = self.staff(Role.FARM_HAND)
        self.set_access(hand_id, can_undo_calvings=True)
        pages = self.set_access(hand_id, page_access=['herd']).get_json()
        self.assertEqual((pages['page_access'], pages['can_undo_calvings']), (['herd'], True))
        for body, message in (({}, 'page_access is required.'),
                              ({'can_undo_calvings': 'yes', 'page_access': []}, 'can_undo_calvings must be true or false.'),
                              ({'can_undo_calvings': False, 'page_access': ['x']}, 'Unknown page access keys: x.')):
            response = self.set_access(hand_id, **body)
            self.assertEqual((response.status_code, response.get_json()['error']), (400, message))
        row = self.client.get(f'/api/hr/staff/{hand_id}', headers=self.headers).get_json()
        self.assertEqual((row['page_access'], row['can_undo_calvings']), (['herd'], True))

    def test_an_owners_own_access_cannot_be_removed(self):
        co_owner_id, _ = self.staff(Role.FARMER)
        response = self.set_access(co_owner_id, can_undo_calvings=False)
        self.assertEqual((response.status_code, response.get_json()['fields']),
                         (400, {'can_undo_calvings': 'owner_always_has_it'}))

    def test_another_farms_staff_is_not_found(self):
        stranger_id, _ = self.staff(Role.FARM_HAND, username='stranger', tenant=make_tenant(name='Other Farm'))
        self.assertEqual(self.set_access(stranger_id, can_undo_calvings=True).status_code, 404)
