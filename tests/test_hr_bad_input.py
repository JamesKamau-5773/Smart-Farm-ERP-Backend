"""HR input that used to be a 500 is a validation error with a field reason."""
from app.models.user import Role
from tests.base import BaseTestCase

STAFF = {'full_name': 'Juma Otieno', 'hire_date': '2026-01-05', 'base_salary': 15000}


class HrBadInputTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)

    def _assert_invalid(self, response, field, message):
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['error'], body['fields']),
                         (400, 'VALIDATION_ERROR', message, {field: 'invalid'}), body)

    def test_register_with_an_unreadable_leave_date(self):
        for field in ('leave_start_date', 'leave_end_date', 'expected_return_date', 'actual_return_date'):
            response = self.client.post('/api/hr/staff', headers=self.headers, json={**STAFF, field: '31/02/2026'})
            self._assert_invalid(response, field, f'{field} must be in YYYY-MM-DD format.')
        camel = self.client.post('/api/hr/staff', headers=self.headers, json={**STAFF, 'leaveStartDate': 'soon'})
        self._assert_invalid(camel, 'leave_start_date', 'leave_start_date must be in YYYY-MM-DD format.')

    def test_payroll_with_an_unreadable_base_salary(self):
        staff = self.client.post('/api/hr/staff', headers=self.headers, json=STAFF)
        self.assertEqual(staff.status_code, 201, staff.get_json())
        response = self.client.post('/api/hr/payroll', headers=self.headers, json={
            'staff_id': staff.get_json()['id'], 'payroll_year': 2026, 'payroll_month': 11, 'base_salary': 'fifteen thousand'})
        self._assert_invalid(response, 'base_salary', 'base_salary must be numeric.')

    def test_staff_create_and_edit_with_an_unreadable_base_salary_answer_as_payroll_does(self):
        # BR-042: one helper for staff create, staff edit and payroll; the key is base_salary as
        # for the leave dates, whichever spelling the request used.
        for bad in ('fifteen thousand', 'NaN', 'Infinity', [15000]):
            created = self.client.post('/api/hr/staff', headers=self.headers, json={**STAFF, 'base_salary': bad})
            self._assert_invalid(created, 'base_salary', 'base_salary must be numeric.')
        camel = {key: value for key, value in STAFF.items() if key != 'base_salary'}
        created = self.client.post('/api/hr/staff', headers=self.headers, json={**camel, 'baseSalary': 'lots'})
        self._assert_invalid(created, 'base_salary', 'base_salary must be numeric.')
        staff_id = self.client.post('/api/hr/staff', headers=self.headers, json=STAFF).get_json()['id']
        for key in ('base_salary', 'baseSalary'):
            edited = self.client.patch(f'/api/hr/staff/{staff_id}', headers=self.headers, json={key: 'lots'})
            self._assert_invalid(edited, 'base_salary', 'base_salary must be numeric.')

    def test_a_negative_base_salary_marks_the_field_everywhere(self):
        staff_id = self.client.post('/api/hr/staff', headers=self.headers, json=STAFF).get_json()['id']
        answers = {
            'create': self.client.post('/api/hr/staff', headers=self.headers, json={**STAFF, 'base_salary': -1}),
            'edit': self.client.patch(f'/api/hr/staff/{staff_id}', headers=self.headers, json={'base_salary': '-1'}),
            'payroll': self.client.post('/api/hr/payroll', headers=self.headers, json={
                'staff_id': staff_id, 'payroll_year': 2026, 'payroll_month': 11, 'base_salary': -1}),
        }
        for label, response in answers.items():
            with self.subTest(label):
                self._assert_invalid(response, 'base_salary', 'base_salary cannot be negative.')

    def test_edit_with_an_unreadable_leave_date_answers_as_register_does(self):
        staff_id = self.client.post('/api/hr/staff', headers=self.headers, json=STAFF).get_json()['id']
        for field in ('leave_start_date', 'leave_end_date', 'expected_return_date', 'actual_return_date'):
            response = self.client.patch(f'/api/hr/staff/{staff_id}', headers=self.headers, json={field: '31/02/2026'})
            self._assert_invalid(response, field, f'{field} must be in YYYY-MM-DD format.')
        cleared = self.client.patch(f'/api/hr/staff/{staff_id}', headers=self.headers, json={'leave_start_date': ''})
        self.assertEqual(cleared.status_code, 200, cleared.get_json())
