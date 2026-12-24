"""A request answered with 400 or above changes nothing, with or without an Idempotency-Key, except what
the server keeps on purpose (a failed password change on the audit trail, a payment M-Pesa refused)."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from sqlalchemy import inspect, text

from app import db
from app.models.account_invitation import AccountInvitation
from app.models.audit import AuditLog
from app.models.finance import Delivery
from app.models.genetics import GeneticProfile, GeneticTraitDefinition, GeneticTraitScore
from app.models.hr import Employee
from app.models.idempotency import IdempotencyRecord
from app.models.livestock import Cow
from app.models.supply import FeedRecipe, MilkDropAlert
from app.models.user import User
from app.services import calving_service
from app.services.account_invitation_service import AccountInvitationService
from tests.test_delivery_batches import URL as BATCH, BatchTestCase
from tests.test_milking_and_breeding_status import StatusTestCase
from tests.test_single_deliveries import URL as SINGLE

WITH_AND_WITHOUT_KEY = (None, 'refused-1')


class SavesNothingMixin:
    def send(self, method, url, body, key=None):
        headers = {**self.headers, **({'Idempotency-Key': key} if key else {})}
        return self.client.open(url, method=method, headers=headers, json=body)

    def database(self):
        """Every row of every table, as another connection sees it: only what was committed."""
        with db.engine.connect() as connection:
            return {table: sorted(map(repr, connection.execute(text(f'SELECT * FROM "{table}"'))))
                    for table in inspect(connection).get_table_names() if table != 'idempotency_records'}

    def assert_saves_nothing(self, method, url, body, status, code, keys=WITH_AND_WITHOUT_KEY):
        db.session.commit()
        before = self.database()
        for key in keys:
            with self.subTest(url=url, key=key):
                response = self.send(method, url, body, key and f'{key}:{uuid4()}')
                answer = response.get_json()
                self.assertEqual((response.status_code, answer.get('code')), (status, code), answer)
                after = self.database()
                self.assertEqual({t: after[t] for t in after if after[t] != before[t]}, {})


class RefusedEditTests(SavesNothingMixin, StatusTestCase):
    """Routes that set some fields before they refuse another."""

    def test_an_animal(self):
        cow = self.cow(tag='COW-1', breed_status='Friesian')
        for url in ('/api/animals/{}', '/api/herd/{}', '/api/operations/api/animals/{}'):
            self.assert_saves_nothing('PATCH', url.format(cow.id), {
                'tag_number': 'COW-9', 'name': 'Changed', 'breed': 'Jersey', 'birth_weight_kg': 'heavy',
            }, 400, 'VALIDATION_ERROR')

    def test_an_employee(self):
        employee = Employee(tenant_id=self.tenant_id, full_name='Jane Wanjiru', hire_date=date(2025, 1, 1),
                            base_salary=10000)
        db.session.add(employee)
        db.session.commit()
        self.assert_saves_nothing('PATCH', f'/api/hr/staff/{employee.id}', {
            'role': 'Manager', 'base_salary': 90000, 'monthly_deduction': 'x'}, 400, 'VALIDATION_ERROR')

    def test_a_vet_visit(self):
        visit = self.send('POST', '/api/medical/records', {
            'date': '2026-07-09', 'cow': self.cow().tag_number, 'reason': 'Routine check',
            'follow_up_status': 'Not Required'}).get_json()['visit']
        self.assert_saves_nothing('PATCH', f"/api/medical/records/{visit['id']}", {
            'severity': 'High', 'diagnosis': 'Mastitis', 'follow_up_status': 'Nonsense'}, 400, 'VALIDATION_ERROR')

    def test_a_feed_recipe(self):
        recipe = FeedRecipe(tenant_id=self.tenant_id, recipe_name='Main Mix', target_protein_percentage=14,
                            recipe_type='main_meal', is_active=True)
        db.session.add(recipe)
        db.session.commit()
        self.assert_saves_nothing('PATCH', f'/api/v1/nutrition/recipes/{recipe.id}', {
            'name': 'Changed', 'target_protein_percentage': 20, 'feeding_group': 'nonsense'}, 400, 'VALIDATION_ERROR')

    def test_the_profile(self):
        other = self.create_user(username='other', password='password', role='FARM_HAND', email='taken@example.com')
        self.assert_saves_nothing('PATCH', '/api/auth/me', {'name': 'Changed Name', 'email': other.email},
                                  409, 'EMAIL_IN_USE')

    def test_a_milk_drop_alert(self):
        alert = MilkDropAlert(tenant_id=self.tenant_id, cow_id=self.cow().id, alert_date=self.today,
                              missing_milk_liters=3, reason='Dropped')
        db.session.add(alert)
        db.session.commit()
        self.assert_saves_nothing('POST', f'/api/production/milk-drop-alerts/{alert.id}/investigate',
                                  {'status': 'nonsense'}, 400, 'VALIDATION_ERROR')


class RefusedRecordTests(SavesNothingMixin, StatusTestCase):
    def test_a_ledger_entry(self):
        for body in ({'transaction_type': 'Expense', 'category': 'Feed', 'amount': -5, 'paid_to': 'Shop'},
                     {'transaction_type': 'Expense', 'category': 'Feed', 'amount': 500, 'paid_to': 'Shop',
                      'date': 'yesterday'}):
            self.assert_saves_nothing('POST', '/api/finance/ledger', body, 400, 'VALIDATION_ERROR')

    def test_a_milk_record(self):
        cow = self.cow()
        body = {'cow_id': cow.id, 'amount': 6, 'session': 'morning', 'milking_date': self.today.isoformat()}
        self.assert_saves_nothing('POST', '/api/production/yield', {**body, 'session': 'night'}, 400, 'VALIDATION_ERROR')
        self.assertEqual(self.send('POST', '/api/production/yield', body).status_code, 201)
        self.assert_saves_nothing('POST', '/api/production/yield', {**body, 'amount': 9}, 409, 'DUPLICATE_MILK_ENTRY')

    def test_an_insemination(self):
        cow = self.cow(pregnancy_status='Open')
        body = {'cow_id': cow.id, 'provided_by': 'VET', 'external_sire_code': 'SIRE-2', 'service_fee': 1500,
                'insemination_date': self.today.isoformat()}
        for url in ('/api/operations/breeding-logs', '/api/breeding'):
            self.assert_saves_nothing('POST', url, {**body, 'service_fee': 'free'}, 400, 'VALIDATION_ERROR')
        self.inseminate(cow, self.today)
        self.assert_saves_nothing('POST', '/api/operations/breeding-logs', body, 409, 'DUPLICATE_INSEMINATION')

    def test_payroll_and_advances(self):
        employee = Employee(tenant_id=self.tenant_id, full_name='Jane Wanjiru', hire_date=date(2025, 1, 1),
                            base_salary=10000)
        db.session.add(employee)
        db.session.commit()
        run = self.send('POST', '/api/hr/payroll/runs', {'payroll_year': 2026, 'payroll_month': 11})
        self.assertEqual(run.status_code, 200, run.get_json())
        run_id = run.get_json().get('run_id') or '2026-11'
        self.assert_saves_nothing('POST', f'/api/hr/payroll/runs/{run_id}/pay', {}, 409, 'CONFLICT')

    def test_a_calving_that_fails_half_way(self):
        """The calf's genetic scores are part of the calving: they used to commit its first half."""
        dam = self.cow(pregnancy_status='Open')
        trait = GeneticTraitDefinition(name='milk_volume', display_name='Milk Volume', category='Production')
        profile = GeneticProfile(cow_id=dam.id, tenant_id=self.tenant_id, source=GeneticProfile.SOURCE_MANUAL)
        db.session.add_all([trait, profile])
        db.session.flush()
        db.session.add(GeneticTraitScore(profile_id=profile.id, trait_definition_id=trait.id, value=20,
                                         reliability=50))
        db.session.commit()
        with mock.patch.object(calving_service, 'CalvingRecord', side_effect=RuntimeError('database went away')):
            self.assert_saves_nothing('POST', f'/api/animals/{dam.id}/calving', {
                'calving_date': self.today.isoformat(), 'delivery_outcome': 'Live Birth', 'calf_tag': 'CALF-1', 'calf_sex': 'Female',
                'create_calf': True, 'sire_pta_scores': {'milk_volume': 30.0}}, 500, 'INTERNAL_ERROR')

    def test_a_member_invite_that_fails_leaves_no_account(self):
        body = {'full_name': 'Jane Wanjiru', 'phone_number': '0712400010', 'role': 'FARM_HAND'}
        with mock.patch.object(AccountInvitationService, 'create_short_invite_token', side_effect=RuntimeError):
            self.assert_saves_nothing('POST', '/api/tenant/members/invite', body, 500, 'INTERNAL_ERROR')
        self.assertEqual(self.send('POST', '/api/tenant/members/invite', body).status_code, 201)
        member = User.query.filter_by(phone_number='+254712400010').one()
        self.assertEqual(AccountInvitation.query.filter_by(account_id=member.id).count(), 1)


class RefusedDeliveryTests(SavesNothingMixin, BatchTestCase):
    def test_a_single_delivery(self):
        for body in ({'liters_delivered': 0}, {'date': 'today'}):
            self.assert_saves_nothing('POST', SINGLE, {
                'customer_id': self.cira.id, 'date': self.day.isoformat(), 'liters_delivered': 5, **body},
                400, 'VALIDATION_ERROR')

    def test_an_edit_of_a_delivery(self):
        delivery = self.post_single().get_json()
        self.assert_saves_nothing('PATCH', f"{SINGLE}/{delivery['id']}", {
            'notes': 'Changed', 'liters_delivered': 9, 'personal_consumption_liters': 10}, 400, 'VALIDATION_ERROR')

    def test_a_payment(self):
        self.assert_saves_nothing('POST', f'/api/finance/customers/{self.cira.id}/payments',
                                  {'amount': -5, 'reference_code': 'ABC123'}, 400, 'VALIDATION_ERROR')

    def test_a_batch_with_one_bad_row(self):
        self.assert_saves_nothing('POST', BATCH, {
            'delivery_date': self.day.isoformat(),
            'rows': [self.row(self.cira, 2), self.row(self.gerald, -1)]}, 400, 'VALIDATION_ERROR')

    def test_a_batch_that_needs_a_confirmation_then_is_confirmed_with_a_new_key(self):
        self.milk(4)
        self.post_single(liters=1)
        rows = [self.row(self.cira, 2), self.row(self.gerald, 3)]
        self.assert_saves_nothing('POST', BATCH, {'delivery_date': self.day.isoformat(), 'rows': rows},
                                  409, 'CONFIRMATION_REQUIRED')
        confirmed = [{**rows[0], 'confirm_repeat': True}, rows[1]]
        first = self.saved(*confirmed, key='confirmed', confirm_over_available=True)
        saved = self.database()
        again = self.save(*confirmed, key='confirmed', confirm_over_available=True)
        self.assertEqual((again.status_code, again.get_json(), again.headers['Idempotency-Replayed']),
                         (201, first, 'true'))
        self.assertEqual(self.database(), saved)
        self.assertEqual(Delivery.query.filter_by(tenant_id=self.tenant_id).count(), 3)
        self.assertEqual((self.balance(self.cira), self.balance(self.gerald)), (Decimal('280.00'), Decimal('165.00')))


class KeyOfARefusedRequestTests(SavesNothingMixin, StatusTestCase):
    """What a key does is as before: only the half-saved changes are gone."""

    def setUp(self):
        super().setUp()
        self.animal = self.cow(tag='COW-1')
        self.url = f'/api/animals/{self.animal.id}'
        self.refused = {'name': 'Changed', 'date_of_birth': 'long ago'}

    def test_the_same_content_gets_the_first_answer(self):
        first = self.send('PATCH', self.url, self.refused, key='k')
        again = self.send('PATCH', self.url, self.refused, key='k')
        self.assertEqual((first.status_code, first.headers['Idempotency-Replayed']), (400, 'false'))
        self.assertEqual((again.status_code, again.get_json(), again.headers['Idempotency-Replayed']),
                         (400, first.get_json(), 'true'))
        record = IdempotencyRecord.query.one()
        self.assertEqual((record.status, record.response_status, record.request_path), ('COMPLETED', 400, self.url))

    def test_different_content_is_refused(self):
        self.send('PATCH', self.url, self.refused, key='k')
        reused = self.send('PATCH', self.url, {'name': 'Changed'}, key='k')
        self.assertEqual((reused.status_code, reused.get_json()['code']), (422, 'IDEMPOTENCY_KEY_REUSED'))
        db.session.expire_all()
        self.assertEqual(db.session.get(Cow, self.animal.id).name, 'COW-1')

    def test_a_retry_that_arrives_before_the_refusal_is_stored_keeps_the_key(self):
        """The refusal is rolled back, then stored. In between, a waiting retry may take the key."""
        from app.services.idempotency_service import IdempotencyService
        complete = IdempotencyService.complete

        def after_a_retry(record, response):
            with db.engine.begin() as other:
                other.execute(IdempotencyRecord.__table__.insert().values(
                    tenant_id=self.tenant_id, actor_id=str(self.farmer.id), idempotency_key='k', status='PROCESSING',
                    request_method='PATCH', request_path=self.url, request_hash='x', created_at=record.created_at))
            return complete(record, response)

        with mock.patch.object(IdempotencyService, 'complete', side_effect=after_a_retry):
            self.assertEqual(self.send('PATCH', self.url, self.refused, key='k').status_code, 400)
        self.assertEqual(IdempotencyRecord.query.one().status, 'PROCESSING')

    def test_a_success_saves_once(self):
        body = {'cow_id': self.animal.id, 'amount': 6, 'session': 'morning',
                'milking_date': (self.today - timedelta(days=1)).isoformat()}
        self.assertEqual(self.send('POST', '/api/production/yield', body, key='k').status_code, 201)
        saved = self.database()
        again = self.send('POST', '/api/production/yield', body, key='k')
        self.assertEqual((again.status_code, again.headers['Idempotency-Replayed']), (201, 'true'))
        self.assertEqual(self.database(), saved)


class KeptOnPurposeTests(SavesNothingMixin, StatusTestCase):
    """Committed by the service before it refuses, so a refusal's rollback leaves them."""

    def test_a_wrong_current_password_is_on_the_audit_trail(self):
        for count, key in enumerate(WITH_AND_WITHOUT_KEY, start=1):
            response = self.send('POST', '/api/auth/password', {
                'current_password': 'wrong', 'new_password': 'NewPass12345', 'confirm_password': 'NewPass12345'}, key)
            self.assertEqual((response.status_code, response.get_json()['code']), (400, 'INVALID_CURRENT_PASSWORD'))
            self.assertEqual(AuditLog.query.filter_by(action='CHANGE_PASSWORD_FAILED').count(), count)
