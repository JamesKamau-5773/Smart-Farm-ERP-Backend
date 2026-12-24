"""Exact responses of the breeding and HR routes, pinned before their services stopped returning
Flask responses: every error path (status, code, message) and the success shapes that no other
test covered. Written and run green against the old services, unchanged after the conversion."""
import io
from datetime import date
from unittest import mock

from app import db
from app.models.hr import Employee
from app.models.livestock import BreedingLog, SemenInventory
from app.models.user import Role
from app.services.media_storage import MediaStorageError
from tests.base import BaseTestCase
from tests.factories import make_cow, make_tenant


def err(status, code, message, fields=None):
    return status, {'code': code, 'error': message, **({'fields': fields} if fields else {})}


# Phase 1e (BR-042): every base_salary error marks the field.
SALARY = {'base_salary': 'invalid'}


class _Case(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.cow = make_cow(tenant=self.tenant, tag_number='COW-1', name='Daisy')
        self.other_cow = make_cow(tenant=self.tenant, tag_number='COW-2', name='Rosa')
        db.session.commit()

    def check(self, cases):
        for label, (method, path, kwargs), (status, body) in cases:
            with self.subTest(label):
                response = getattr(self.client, method)(path, headers=self.headers, **kwargs)
                self.assertEqual((response.status_code, response.get_json()), (status, body), label)


class BreedingResponsesTestCase(_Case):

    def _semen(self, **fields):
        item = SemenInventory(tenant_id=self.tenant.id, bull_name=fields.pop('bull_name', 'Bravo'),
                              straw_code=fields.pop('straw_code', 'STRAW-1'), breed='Friesian',
                              stock_level=fields.pop('stock_level', 3), **fields)
        db.session.add(item)
        db.session.commit()
        return item

    def _log(self, **payload):
        body = {'cow_id': self.cow.id, 'insemination_date': '2026-11-01', 'provided_by': 'VET',
                'external_sire_code': 'SIRE-9', **payload}
        response = self.client.post('/api/breeding', json=body, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def _heat(self, cow=None):
        response = self.client.post('/api/v1/breeding/heat-observations', headers=self.headers,
                                    json={'cow_id': (cow or self.cow).id, 'observed_at': '2026-10-31T06:00:00'})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def test_heat_observation_errors(self):
        url = '/api/v1/breeding/heat-observations'
        self.check([
            ('unknown cow', ('post', url, {'json': {'cow_id': 999}}), err(404, 'NOT_FOUND', 'Cow not found for this tenant.')),
            ('no observed_at', ('post', url, {'json': {'cow_id': self.cow.id}}), err(400, 'VALIDATION_ERROR', 'observed_at is required.')),
            ('bad observed_at', ('post', url, {'json': {'cow_id': self.cow.id, 'observed_at': 'soon'}}),
             err(400, 'VALIDATION_ERROR', 'observed_at must be a valid ISO date-time.')),
            ('bad intensity', ('post', url, {'json': {'cow_id': self.cow.id, 'observed_at': '2026-10-31T06:00', 'intensity': 'x'}}),
             err(400, 'VALIDATION_ERROR', 'intensity must be LOW, MEDIUM, or HIGH.')),
            ('bad signs', ('post', url, {'json': {'cow_id': self.cow.id, 'observed_at': '2026-10-31T06:00', 'signs': ['ok', '']}}),
             err(400, 'VALIDATION_ERROR', 'signs must be a list of non-empty strings.')),
            ('list for unknown cow', ('get', f'{url}?cow_id=999', {}), err(404, 'NOT_FOUND', 'Cow not found for this tenant.')),
        ])

    def test_semen_inventory_errors_and_success(self):
        url = '/api/operations/semen-inventory'
        self._semen()
        response = self.client.post(url, headers=self.headers, json={'bull_name': 'Zulu', 'straw_code': 'Z-1', 'breed': 'Jersey', 'stock_level': 4})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json(), {'message': 'Semen inventory item created.', 'id': response.get_json()['id'],
                                               'bull_name': 'Zulu', 'straw_code': 'Z-1', 'stock_level': 4})
        self.check([
            ('missing fields', ('post', url, {'json': {'bull_name': 'X'}}), err(400, 'VALIDATION_ERROR', 'bull_name, straw_code, and breed are required.')),
            ('duplicate straw', ('post', url, {'json': {'bull_name': 'X', 'straw_code': 'STRAW-1', 'breed': 'B'}}),
             err(409, 'CONFLICT', 'straw_code already exists for this tenant.')),
            ('negative stock', ('post', url, {'json': {'bull_name': 'X', 'straw_code': 'S-2', 'breed': 'B', 'stock_level': -1}}),
             err(400, 'VALIDATION_ERROR', 'stock_level cannot be negative.')),
            ('bad stock', ('post', url, {'json': {'bull_name': 'X', 'straw_code': 'S-3', 'breed': 'B', 'stock_level': 'many'}}),
             err(400, 'VALIDATION_ERROR', 'stock_level must be an integer.')),
        ])

    def test_semen_inventory_gives_the_total_straws_of_this_farm_only(self):
        other = make_tenant(name='Other Farm')
        for tenant, code, stock in ((self.tenant, 'A-1', 4), (self.tenant, 'B-2', 0), (self.tenant, 'C-3', 7), (other, 'X-9', 50)):
            db.session.add(SemenInventory(tenant_id=tenant.id, bull_name=code, straw_code=code, breed='Jersey', stock_level=stock))
        db.session.commit()
        body = self.client.get('/api/operations/semen-inventory', headers=self.headers).get_json()
        self.assertEqual([(row['straw_code'], row['stock_level']) for row in body['items']], [('C-3', 7), ('B-2', 0), ('A-1', 4)])
        self.assertEqual(body['summary'], {'total_straws': 11})

    def test_log_insemination_success_shape(self):
        semen = self._semen()
        body = self._log(provided_by='FARM', semen_id=semen.id, external_sire_code=None)
        for key in ('id', 'cow_id', 'provided_by', 'insemination_date', 'expected_calving_date', 'status'):
            self.assertIn(key, body)
        self.assertEqual((body['cow_id'], body['provided_by'], body['status']), (self.cow.id, 'FARM', 'Pending'))
        self.assertEqual(db.session.get(SemenInventory, semen.id).stock_level, 2)

    def test_log_insemination_errors(self):
        url = '/api/breeding'
        base = {'cow_id': self.cow.id, 'insemination_date': '2026-11-01'}
        heat_other = self._heat(self.other_cow)
        heat_used = self._heat()
        self._log(heat_observation_id=heat_used['id'])
        self.check([
            ('bad provider', ('post', url, {'json': {**base, 'provided_by': 'NEIGHBOUR'}}), err(400, 'VALIDATION_ERROR', 'provided_by must be FARM or VET.')),
            ('missing cow/date', ('post', url, {'json': {'provided_by': 'VET'}}), err(400, 'VALIDATION_ERROR', 'cow_id and insemination_date are required.')),
            ('farm without semen', ('post', url, {'json': {**base, 'provided_by': 'FARM'}}),
             err(400, 'VALIDATION_ERROR', 'semen_id is required when provided_by is FARM.')),
            ('bad date', ('post', url, {'json': {**base, 'insemination_date': '01/11/2026', 'provided_by': 'VET', 'external_sire_code': 'S'}}),
             err(400, 'VALIDATION_ERROR', 'Invalid insemination_date format (YYYY-MM-DD).')),
            ('unknown cow', ('post', url, {'json': {**base, 'cow_id': 999, 'provided_by': 'VET', 'external_sire_code': 'S'}}),
             err(404, 'NOT_FOUND', 'Cow not found.')),
            ('unknown heat', ('post', url, {'json': {**base, 'provided_by': 'VET', 'external_sire_code': 'S', 'heat_observation_id': 999}}),
             err(404, 'NOT_FOUND', 'Heat observation not found for this tenant.')),
            ('heat of other cow', ('post', url, {'json': {**base, 'provided_by': 'VET', 'external_sire_code': 'S', 'heat_observation_id': heat_other['id']}}),
             err(400, 'VALIDATION_ERROR', 'Heat observation belongs to a different cow.')),
            ('heat already used', ('post', url, {'json': {**base, 'provided_by': 'VET', 'external_sire_code': 'S', 'heat_observation_id': heat_used['id']}}),
             err(409, 'CONFLICT', 'Heat observation is already linked to an insemination.')),
            ('unknown semen', ('post', url, {'json': {**base, 'provided_by': 'FARM', 'semen_id': 'NOPE'}}),
             err(404, 'NOT_FOUND', 'Semen inventory item not found for this tenant.')),
            ('vet without sire', ('post', url, {'json': {**base, 'provided_by': 'VET'}}),
             err(400, 'VALIDATION_ERROR', 'external_sire_code is required when provided_by is VET.')),
            ('bad pta', ('post', url, {'json': {**base, 'provided_by': 'VET', 'external_sire_code': 'S', 'sire_pta_scores': {'milk': 'x'}}}),
             err(400, 'VALIDATION_ERROR', "Invalid PTA value for trait 'milk'.")),
            ('bad fee', ('post', url, {'json': {**base, 'provided_by': 'VET', 'external_sire_code': 'S', 'service_fee': -5}}),
             err(400, 'VALIDATION_ERROR', 'service_fee must be a non-negative number.')),
        ])

    def test_update_insemination_errors(self):
        empty_semen = self._semen(straw_code='EMPTY', bull_name='Empty', stock_level=0)
        heat_other = self._heat(self.other_cow)
        heat_used = self._heat()
        # An earlier insemination holds heat_used; a later one supersedes it, so the record
        # being edited is the latest (only pending records can be edited).
        self._log(heat_observation_id=heat_used['id'], insemination_date='2026-11-01')
        log = self._log(insemination_date='2026-11-02')
        url = f"/api/operations/breeding-logs/{log['id']}"
        base = {'insemination_date': '2026-11-03'}
        self.check([
            ('unknown log', ('put', '/api/operations/breeding-logs/999', {'json': base}), err(404, 'NOT_FOUND', 'Breeding log not found for this tenant.')),
            ('unknown cow', ('put', url, {'json': {**base, 'cow_id': 999}}), err(404, 'NOT_FOUND', 'Cow not found for this tenant.')),
            ('no date', ('put', url, {'json': {'cow_id': self.cow.id}}), err(400, 'VALIDATION_ERROR', 'insemination_date is required.')),
            ('bad date', ('put', url, {'json': {'insemination_date': 'tomorrow'}}), err(400, 'VALIDATION_ERROR', 'Invalid insemination_date format (YYYY-MM-DD).')),
            ('bad provider', ('put', url, {'json': {**base, 'provided_by': 'X'}}), err(400, 'VALIDATION_ERROR', 'provided_by must be FARM or VET.')),
            ('farm without semen', ('put', url, {'json': {**base, 'provided_by': 'FARM'}}),
             err(400, 'VALIDATION_ERROR', 'semen_id is required when provided_by is FARM.')),
            ('unknown semen', ('put', url, {'json': {**base, 'provided_by': 'FARM', 'semen_id': 'NOPE'}}),
             err(404, 'NOT_FOUND', 'Semen inventory item not found for this tenant.')),
            ('no straws left', ('put', url, {'json': {**base, 'provided_by': 'FARM', 'semen_id': empty_semen.id}}),
             err(409, 'CONFLICT', 'No semen straws are available for the selected inventory item.')),
            ('bad fee', ('put', url, {'json': {**base, 'service_fee': 'lots'}}), err(400, 'VALIDATION_ERROR', 'service_fee must be a non-negative number.')),
            ('unknown heat', ('put', url, {'json': {**base, 'heat_observation_id': 999}}), err(404, 'NOT_FOUND', 'Heat observation not found for this tenant.')),
            ('heat of other cow', ('put', url, {'json': {**base, 'heat_observation_id': heat_other['id']}}),
             err(400, 'VALIDATION_ERROR', 'Heat observation belongs to a different cow.')),
            ('heat linked elsewhere', ('put', url, {'json': {**base, 'heat_observation_id': heat_used['id']}}),
             err(409, 'CONFLICT', 'Heat observation is already linked to another insemination.')),
        ])
        db.session.get(BreedingLog, log['id']).external_sire_code = None
        db.session.commit()
        self.check([('vet without sire', ('put', url, {'json': {**base, 'provided_by': 'VET'}}),
                     err(400, 'VALIDATION_ERROR', 'external_sire_code is required when provided_by is VET.'))])

    def test_status_and_outcome_errors(self):
        log = self._log()
        self.check([
            ('bad status', ('put', f"/api/operations/breeding-logs/{log['id']}/status", {'json': {'status': 'Maybe'}}),
             err(400, 'VALIDATION_ERROR', 'status must be one of Pending, Pregnant, Failed, Calved.')),
            ('unknown log status', ('put', '/api/operations/breeding-logs/999/status', {'json': {'status': 'Pregnant'}}),
             err(404, 'NOT_FOUND', 'Breeding log not found for this tenant.')),
            ('alias unknown log', ('patch', '/api/breeding/999', {'json': {'status': 'Failed'}}),
             err(404, 'NOT_FOUND', 'Breeding log not found for this tenant.')),
            ('bad outcome', ('patch', f"/api/v1/breeding/insemination/{log['id']}/outcome", {'json': {'status': 'Pending'}}),
             err(400, 'VALIDATION_ERROR', 'Invalid outcome status')),
            ('unknown log outcome', ('patch', '/api/v1/breeding/insemination/999/outcome', {'json': {'status': 'Pregnant'}}),
             err(404, 'NOT_FOUND', 'Breeding log not found for this tenant.')),
        ])
        # The breeding timing fields (days_post_ai, the due flags) are added to these responses.
        timing = {'return_to_heat_check_due': False, 'pregnancy_check_due': False}
        response = self.client.patch(f"/api/v1/breeding/insemination/{log['id']}/outcome", json={'status': 'Pregnant'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual({'message': 'Insemination marked as Pregnant', 'id': log['id'], 'status': 'Pregnant', **timing}.items(),
                             response.get_json().items())
        self.assertIsInstance(response.get_json()['days_post_ai'], int)
        response = self.client.put(f"/api/operations/breeding-logs/{log['id']}/status", json={'status': 'Failed'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual({'message': 'Breeding status updated.', 'id': log['id'], 'status': 'Failed', **timing}.items(),
                             response.get_json().items())

    def test_outcome_for_a_log_whose_cow_is_not_in_the_herd(self):
        stray = make_cow(tenant=make_tenant(name='Other Farm'), tag_number='STRAY')
        log = BreedingLog(tenant_id=self.tenant.id, cow_id=stray.id, insemination_date=date(2026, 11, 1),
                          provided_by='VET', external_sire_code='S', status='Pending')
        db.session.add(log)
        db.session.commit()
        self.check([('cow elsewhere', ('patch', f'/api/v1/breeding/insemination/{log.id}/outcome', {'json': {'status': 'Pregnant'}}),
                     err(404, 'NOT_FOUND', 'Livestock not found in registry.'))])

    def test_certificate_errors(self):
        log = self._log()
        url = f"/api/operations/breeding-logs/{log['id']}/certificate"
        png = b'\x89PNG\r\n\x1a\n' + b'\0' * 64

        def upload(name, content=png, path=url):
            return ('post', path, {'data': {'file': (io.BytesIO(content), name)}, 'content_type': 'multipart/form-data'})

        self.check([
            ('no file', ('post', url, {'data': {}, 'content_type': 'multipart/form-data'}), err(400, 'VALIDATION_ERROR', 'No certificate file was provided.')),
            # Werkzeug drops a file part without a name, so the request has no file at all.
            ('empty filename', upload(''), err(400, 'VALIDATION_ERROR', 'No certificate file was provided.')),
            ('unknown log', upload('c.png', path='/api/operations/breeding-logs/999/certificate'),
             err(404, 'NOT_FOUND', 'Breeding log not found for this tenant.')),
            ('unusable name', upload('...'), err(400, 'VALIDATION_ERROR', 'File name is invalid.')),
        ])
        with mock.patch('app.services.breeding_service.MediaStorage.save_public', side_effect=MediaStorageError('down')):
            self.check([('storage down', upload('c.png'), err(502, 'UPSTREAM_ERROR', "The certificate couldn't be stored. Try again."))])


class HrResponsesTestCase(_Case):

    def _employee(self, **fields):
        employee = Employee(tenant_id=self.tenant.id, full_name=fields.pop('full_name', 'Wanjiru'), hire_date=date(2025, 1, 1),
                            base_salary=15000, **fields)
        db.session.add(employee)
        db.session.commit()
        return employee

    def test_register_errors(self):
        self._employee(id_number='ID-1')
        url = '/api/hr/staff'
        base = {'full_name': 'Otieno', 'hire_date': '2026-01-01', 'base_salary': 12000}
        self.check([
            ('missing fields', ('post', url, {'json': {'full_name': 'A'}}), err(400, 'VALIDATION_ERROR', 'full_name, hire_date, and base_salary are required.')),
            ('bad hire date', ('post', url, {'json': {**base, 'hire_date': 'jan'}}), err(400, 'VALIDATION_ERROR', 'hire_date must be in YYYY-MM-DD format.')),
            ('duplicate id', ('post', url, {'json': {**base, 'id_number': 'ID-1'}}),
             err(409, 'CONFLICT', 'An employee with this id_number already exists for this tenant.')),
            ('negative salary', ('post', url, {'json': {**base, 'base_salary': -1}}), err(400, 'VALIDATION_ERROR', 'base_salary cannot be negative.', SALARY)),
            ('bad salary', ('post', url, {'json': {**base, 'base_salary': 'lots'}}), err(400, 'VALIDATION_ERROR', 'base_salary must be numeric.', SALARY)),
            ('negative loan', ('post', url, {'json': {**base, 'loan_balance': -5}}),
             err(400, 'VALIDATION_ERROR', 'loan_balance and monthly_deduction cannot be negative.')),
            ('bad leave days', ('post', url, {'json': {**base, 'unpaid_leave_days_this_month': 'x'}}),
             err(400, 'VALIDATION_ERROR', 'unpaid_leave_days_this_month must be an integer.')),
        ])
        # The one changed text: Python's decimal error used to be the message.
        self.check([('bad loan', ('post', url, {'json': {**base, 'loan_balance': 'lots'}}),
                     err(400, 'VALIDATION_ERROR', 'loan_balance and monthly_deduction must be numeric.'))])
        response = self.client.post(url, json={**base, 'status': 'SLEEPING'}, headers=self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')

    def test_unknown_employee(self):
        message = err(404, 'NOT_FOUND', 'Employee not found for this tenant.')
        self.check([
            ('get', ('get', '/api/hr/staff/staff_999', {}), message),
            ('update', ('patch', '/api/hr/staff/staff_999', {'json': {'role': 'x'}}), message),
            ('verify', ('post', '/api/hr/staff/staff_999/verify-return', {'json': {'returned': True}}), message),
            ('payroll', ('post', '/api/hr/payroll', {'json': {'staff_id': 999, 'payroll_year': 2026, 'payroll_month': 1}}), message),
        ])

    def test_update_errors(self):
        employee = self._employee(loan_balance=0)
        url = f'/api/hr/staff/staff_{employee.id}'
        self.check([
            ('bad hire date', ('patch', url, {'json': {'hire_date': 'x'}}), err(400, 'VALIDATION_ERROR', 'hire_date must be in YYYY-MM-DD format.')),
            ('empty hire date', ('patch', url, {'json': {'hire_date': ''}}), err(400, 'VALIDATION_ERROR', 'hire_date is required.')),
            ('negative salary', ('patch', url, {'json': {'base_salary': -1}}), err(400, 'VALIDATION_ERROR', 'base_salary cannot be negative.', SALARY)),
            ('bad salary', ('patch', url, {'json': {'base_salary': 'x'}}), err(400, 'VALIDATION_ERROR', 'base_salary must be numeric.', SALARY)),
            ('bad loan', ('patch', url, {'json': {'loan_balance': 'x'}}), err(400, 'VALIDATION_ERROR', 'loan_balance must be numeric.')),
            ('negative deduction', ('patch', url, {'json': {'monthly_deduction': -1}}), err(400, 'VALIDATION_ERROR', 'monthly_deduction cannot be negative.')),
            ('bad deduction', ('patch', url, {'json': {'monthly_deduction': 'x'}}), err(400, 'VALIDATION_ERROR', 'monthly_deduction must be numeric.')),
            # Changed in Phase 1c: the same answer as on register, with the field's reason.
            ('bad leave date', ('patch', url, {'json': {'leave_start_date': 'x'}}),
             (400, {'code': 'VALIDATION_ERROR', 'error': 'leave_start_date must be in YYYY-MM-DD format.',
                    'fields': {'leave_start_date': 'invalid'}})),
            ('bad leave days', ('patch', url, {'json': {'unpaid_leave_days_this_month': -1}}),
             err(400, 'VALIDATION_ERROR', 'unpaid_leave_days_this_month must be greater than or equal to 0.')),
        ])
        response = self.client.patch(url, json={'status': 'SLEEPING'}, headers=self.headers)
        self.assertEqual((response.status_code, response.get_json()['code']), (400, 'VALIDATION_ERROR'))

    def test_verify_return_requires_an_answer(self):
        employee = self._employee()
        self.check([('no answer', ('post', f'/api/hr/staff/staff_{employee.id}/verify-return', {'json': {'note': 'x'}}),
                     err(400, 'VALIDATION_ERROR', 'returned is required.'))])

    def test_payroll_errors(self):
        employee = self._employee()
        url = '/api/hr/payroll'
        base = {'staff_id': employee.id, 'payroll_year': 2026, 'payroll_month': 3}
        created = self.client.post(url, json=base, headers=self.headers)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.get_json()['message'], 'Payroll record created successfully.')
        other = {**base, 'payroll_month': 4}
        self.check([
            ('missing', ('post', url, {'json': {'staff_id': employee.id}}), err(400, 'VALIDATION_ERROR', 'staff_id, payroll_year, and payroll_month are required.')),
            ('bad month', ('post', url, {'json': {**other, 'payroll_month': 13}}), err(400, 'VALIDATION_ERROR', 'payroll_month must be between 1 and 12.')),
            ('not integers', ('post', url, {'json': {**other, 'payroll_year': 'this'}}),
             err(400, 'VALIDATION_ERROR', 'staff_id, payroll_year, and payroll_month must be integers.')),
            ('duplicate', ('post', url, {'json': base}), err(409, 'CONFLICT', 'Payroll already exists for this employee and period.')),
            ('negative bonus', ('post', url, {'json': {**other, 'bonuses': -1}}), err(400, 'VALIDATION_ERROR', 'bonuses and deductions cannot be negative.')),
            ('bad bonus', ('post', url, {'json': {**other, 'bonuses': 'x'}}), err(400, 'VALIDATION_ERROR', 'bonuses and deductions must be numeric.')),
            ('negative salary', ('post', url, {'json': {**other, 'base_salary': -1}}), err(400, 'VALIDATION_ERROR', 'base_salary cannot be negative.', SALARY)),
            ('bad payment date', ('post', url, {'json': {**other, 'payment_date': 'x'}}), err(400, 'VALIDATION_ERROR', 'payment_date must be in YYYY-MM-DD format.')),
            ('bad status', ('post', url, {'json': {**other, 'status': 'Later'}}), err(400, 'VALIDATION_ERROR', 'status must be Pending or Paid.')),
        ])

    def test_other_tenant_staff_is_not_found(self):
        other = make_tenant(name='Other Farm')
        employee = Employee(tenant_id=other.id, full_name='Elsewhere', hire_date=date(2025, 1, 1), base_salary=1)
        db.session.add(employee)
        db.session.commit()
        self.check([('other tenant', ('get', f'/api/hr/staff/staff_{employee.id}', {}),
                     err(404, 'NOT_FOUND', 'Employee not found for this tenant.'))])


class ServiceContractTestCase(BaseTestCase):
    """The services return plain data and raise ApiError; the routes build the responses."""

    def test_services_return_data(self):
        from app.services.breeding_service import BreedingService
        from app.services.hr_service import HRService

        self.assertEqual(HRService.list_employees(self.tenant.id), [])
        self.assertEqual(BreedingService.list_semen_inventory(self.tenant.id),
                         {'items': [], 'summary': {'total_straws': 0}})
        self.assertEqual(BreedingService.list_heat_observations(self.tenant.id), {'items': []})

    def test_errors_are_api_errors(self):
        from werkzeug.datastructures import FileStorage

        from app.services.breeding_service import BreedingService
        from app.utils.api_errors import ApiError

        # Not reachable over HTTP (Werkzeug drops a nameless file part); still the same error.
        with self.assertRaises(ApiError) as caught:
            BreedingService.attach_certificate_image(self.tenant.id, 1, FileStorage(io.BytesIO(b'x'), filename=''))
        self.assertEqual((caught.exception.code, caught.exception.message, caught.exception.status),
                         ('VALIDATION_ERROR', 'Invalid certificate file.', 400))
