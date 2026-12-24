"""Archiving a buyer of the Buyers page, and the permission flags on the buyer answers (BR-067)."""
from __future__ import annotations

from decimal import Decimal

from app import db
from app.models.audit import AuditLog
from app.models.finance import Customer, Delivery, Transaction
from app.models.user import Role
from app.services import customer_permissions
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_customer, make_tenant

FINANCE = '/api/finance'
CUSTOMERS = f'{FINANCE}/customers'
ROLES = (Role.FARMER, Role.FARM_ADMIN, Role.ADMIN, Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND, Role.VET)


class ArchiveTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.owner = self.auth_user
        self.day = farm_today().isoformat()
        self.cira = make_customer(tenant=self.tenant, name='Mama Cira', phone_number='0712000101', account_balance=0,
                                  agreed_rate_per_liter=60)
        db.session.commit()

    def archive(self, customer_id=None, headers=None, **body):
        return self.client.post(f'{CUSTOMERS}/{customer_id or self.cira.id}/archive', headers=headers or self.headers, json=body)

    def restore(self, customer_id=None):
        return self.client.post(f'{CUSTOMERS}/{customer_id or self.cira.id}/restore', headers=self.headers)

    def listed(self, **query):
        response = self.client.get(CUSTOMERS, headers=self.headers, query_string=query)
        self.assertEqual(response.status_code, 200, response.get_json())
        return [item['id'] for item in response.get_json()['items']]

    def deliver(self, liters=2, **extra):
        return self.client.post(f'{FINANCE}/deliveries', headers=self.headers, json={
            'customer_id': self.cira.id, 'date': self.day, 'liters_delivered': liters, **extra})

    def balance(self):
        db.session.expire_all()
        return db.session.get(Customer, self.cira.id).account_balance

    def totals(self, status=None):
        query = {'status': status} if status else {}
        summary = self.client.get(CUSTOMERS, headers=self.headers, query_string=query).get_json()['summary']
        return summary['total_outstanding_kes'], summary['archived_outstanding_kes']


class ArchiveTests(ArchiveTestCase):
    def test_an_archived_buyer_is_hidden_refuses_new_deliveries_keeps_history_and_can_be_restored(self):
        self.assertEqual(self.deliver().status_code, 201)
        paid = self.client.post(f'{CUSTOMERS}/{self.cira.id}/payments', headers=self.headers,
                                json={'amount': 120, 'payment_method': 'cash'})
        self.assertEqual(paid.status_code, 201, paid.get_json())
        history = (Delivery.query.count(), Transaction.query.filter_by(customer_id=self.cira.id).count())

        response = self.archive()
        self.assertEqual((response.status_code, response.get_json()['is_active']), (200, False))
        self.assertNotIn(self.cira.id, self.listed())
        self.assertIn(self.cira.id, self.listed(status='archived'))
        self.assertIn(self.cira.id, self.listed(status='all'))
        self.assertEqual(self.client.get(CUSTOMERS, headers=self.headers, query_string={'status': 'gone'}).get_json()['fields'],
                         {'status': 'invalid'})

        refused = self.deliver()
        self.assertEqual((refused.status_code, refused.get_json()['fields']), (400, {'customer_id': 'inactive'}))
        preview = self.client.get(f'{FINANCE}/deliveries/preview', headers=self.headers, query_string={
            'customer_id': self.cira.id, 'date': self.day, 'liters_delivered': 2})
        self.assertEqual((preview.status_code, preview.get_json()['fields']), (400, {'customer_id': 'inactive'}))

        self.assertEqual((Delivery.query.count(), Transaction.query.filter_by(customer_id=self.cira.id).count()), history)
        self.assertEqual(self.client.get(f'{CUSTOMERS}/{self.cira.id}', headers=self.headers).status_code, 200)
        ledger = self.client.get(f'{FINANCE}/ledger', headers=self.headers, query_string={'customer_id': self.cira.id})
        self.assertEqual(len(ledger.get_json()['items']), history[1])

        self.assertEqual((self.restore().status_code, self.listed().count(self.cira.id)), (200, 1))
        self.assertEqual(self.deliver(confirm_repeat=True).status_code, 201)  # a second delivery that day

    def test_a_buyer_who_owes_is_archived_only_after_confirming_the_balance_stays(self):
        self.cira.account_balance = Decimal('500')
        db.session.commit()
        for label, response in (('archive route', self.archive()),
                                ('edit form', self.client.patch(f'{CUSTOMERS}/{self.cira.id}', headers=self.headers,
                                                                json={'is_active': False}))):
            with self.subTest(label):
                body = response.get_json()
                self.assertEqual((response.status_code, body['code'], body['details']),
                                 (409, 'CUSTOMER_ARCHIVE_CONFIRM_BALANCE', {'balance': 500.0}))
                self.assertIn(self.cira.id, self.listed())
        self.assertEqual(self.archive(confirm_balance_kept='yes').status_code, 409)  # only a JSON true confirms
        self.assertEqual(self.archive(confirm_balance_kept=True).status_code, 200)
        self.assertEqual(self.balance(), Decimal('500.00'))
        report = self.client.get('/api/reports/dairy-unit-economics', headers=self.headers).get_json()
        self.assertEqual(report['receivables']['current_outstanding_kes'], 500.0)
        # The balance stays on record and can still be settled.
        paid = self.client.post(f'{CUSTOMERS}/{self.cira.id}/payments', headers=self.headers,
                                json={'amount': 200, 'payment_method': 'cash'})
        self.assertEqual(paid.status_code, 201, paid.get_json())
        self.assertEqual(self.balance(), Decimal('300.00'))

    def test_archiving_a_buyer_who_owes_does_not_change_total_outstanding(self):
        self.cira.account_balance = Decimal('500')
        make_customer(tenant=self.tenant, name='Hotel', phone_number='0712000102', account_balance=Decimal('100'))
        make_customer(tenant=make_tenant(name='Other Farm'), name='Stranger', phone_number='0712000177',
                      account_balance=Decimal('900'))
        db.session.commit()
        self.assertEqual(self.totals(), ('600.00', '0.00'))
        self.assertEqual(self.archive(confirm_balance_kept=True).status_code, 200)
        for status in (None, 'active', 'archived', 'all'):
            with self.subTest(status=status):
                self.assertEqual(self.totals(status), ('600.00', '500.00'))

    def test_archive_and_restore_record_who_and_when(self):
        self.assertIsNone(self.client.get(f'{CUSTOMERS}/{self.cira.id}', headers=self.headers).get_json()['archive_change'])
        archived = self.archive().get_json()['archive_change']
        self.assertEqual((archived['action'], archived['by_user_id']), ('archived', self.owner.id))
        self.assertTrue(archived['at'])
        self.assertIn('by_name', archived)
        self.archive()  # already archived: nothing changes, so nothing is recorded
        listed = self.client.get(CUSTOMERS, headers=self.headers, query_string={'status': 'archived'}).get_json()['items']
        self.assertEqual(listed[0]['archive_change'], archived)

        restored = self.restore().get_json()['archive_change']
        self.assertEqual((restored['action'], restored['by_user_id']), ('restored', self.owner.id))
        logs = AuditLog.query.filter_by(entity_type='Customer', entity_id=self.cira.id).order_by(AuditLog.id).all()
        self.assertEqual([(log.action, log.user_id) for log in logs],
                         [('CUSTOMER_ARCHIVED', self.owner.id), ('CUSTOMER_RESTORED', self.owner.id)])

    def test_another_farms_buyer_is_not_found(self):
        stranger = make_customer(tenant=make_tenant(name='Other Farm'), name='Stranger', phone_number='0712000177')
        db.session.commit()
        self.assertEqual((self.archive(stranger.id).status_code, self.restore(stranger.id).status_code), (404, 404))
        db.session.expire_all()
        self.assertEqual(db.session.get(Customer, stranger.id).status, Customer.ACTIVE)


class PermissionFlagTests(ArchiveTestCase):
    def test_the_flags_match_what_the_routes_allow_for_each_role(self):
        may_archive = set()
        for number, role in enumerate(ROLES, start=1):
            self.client.environ_base['REMOTE_ADDR'] = f'10.67.0.{number}'  # sign-ins are limited per address
            headers = self.headers if role == Role.FARMER else self.get_auth_headers(role)
            self.client.delete_cookie('access_token_cookie')
            user = self.owner if role == Role.FARMER else self.auth_user
            for pages in (None, [], ['customers'], ['finance']):  # None: the role's own pages
                user.page_access = pages
                db.session.commit()
                flags = customer_permissions.for_user(user)
                allowed = {
                    'can_adjust_balance': self.client.post(f'{CUSTOMERS}/{self.cira.id}/adjustments', headers=headers,
                                                           json={}).status_code != 403,
                    'can_correct_payments': self.client.post(f'{FINANCE}/transactions/999999/corrections', headers=headers,
                                                             json={}).status_code != 403,
                    'can_archive': self.client.post(f'{CUSTOMERS}/999999/archive', headers=headers).status_code != 403,
                }
                with self.subTest(role=role, pages=pages):
                    self.assertEqual(flags, allowed)
                listed = self.client.get(CUSTOMERS, headers=headers)
                if listed.status_code == 200:
                    with self.subTest(role=role, pages=pages, answer='list'):
                        self.assertEqual(listed.get_json()['permissions'], flags)
                if flags['can_archive'] and pages is None:
                    may_archive.add(role)
        self.assertEqual(may_archive, {Role.FARMER, Role.FARM_ADMIN, Role.ADMIN, Role.FARM_MANAGER})
        db.session.expire_all()
        self.assertEqual((db.session.get(Customer, self.cira.id).status, Transaction.query.count()), (Customer.ACTIVE, 0))
