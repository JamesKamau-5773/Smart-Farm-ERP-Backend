"""A buyer's details on create and edit (BR-063), and the balance, which neither may set."""
from __future__ import annotations

from decimal import Decimal

from app import db
from app.models.finance import Customer
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_customer

URL = '/api/finance/customers'
DETAILS = {'contact_person': 'Wanjiku Kamau', 'email': 'kiosk@example.com', 'address': 'Stall 4, Limuru market',
           'customer_type': 'cooperative'}
NONE_GIVEN = dict.fromkeys(DETAILS)


class BuyerDetailsTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.saved = make_customer(tenant=self.tenant, name='Mama Cira', phone_number='0712000101', account_balance=500)
        db.session.commit()

    def create(self, **body):
        return self.client.post(URL, headers=self.headers, json={
            'name': 'Kiosk', 'phone_number': '0712000199', 'agreed_rate_per_liter': 60, **body})

    def edit(self, **body):
        return self.client.patch(f'{URL}/{self.saved.id}', headers=self.headers, json=body)

    def details(self, customer_id):
        """As one buyer and as a row of the list."""
        one = self.client.get(f'{URL}/{customer_id}', headers=self.headers).get_json()
        listed = next(row for row in self.client.get(URL, headers=self.headers).get_json()['items']
                      if row['id'] == customer_id)
        self.assertEqual(one, listed)
        return {field: one[field] for field in DETAILS}

    def assert_field_refused(self, response, field, reason):
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['fields']),
                         (400, 'VALIDATION_ERROR', {field: reason}), body)


class DetailsTests(BuyerDetailsTestCase):
    def test_a_new_buyer_keeps_them(self):
        response = self.create(**DETAILS)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual({field: response.get_json()[field] for field in DETAILS}, DETAILS)
        self.assertEqual(self.details(response.get_json()['id']), DETAILS)

    def test_an_edit_changes_only_the_ones_sent_and_empties_the_blank_ones(self):
        self.assertEqual(self.details(self.saved.id), NONE_GIVEN)  # a buyer saved before them
        response = self.edit(**DETAILS)
        self.assertEqual((response.status_code, {field: response.get_json()[field] for field in DETAILS}), (200, DETAILS))
        self.edit(address='  Stall 9 ', email='')
        self.assertEqual(self.details(self.saved.id), {**DETAILS, 'address': 'Stall 9', 'email': None})

    def test_ones_that_cannot_be_saved_are_refused_and_nothing_changes(self):
        for field, value, reason in (('contact_person', 'x' * 121, 'too_long'), ('email', 'x' * 110 + '@example.com', 'too_long'),
                                     ('address', 'x' * 256, 'too_long'), ('customer_type', 'x' * 51, 'too_long'),
                                     ('email', 'not an address', 'invalid'), ('address', 12, 'invalid')):
            with self.subTest(field=field, reason=reason):
                self.assert_field_refused(self.create(**{field: value}), field, reason)
                self.assert_field_refused(self.edit(name='Changed', **{field: value}), field, reason)
        self.assertEqual([c.name for c in Customer.query.filter_by(tenant_id=self.tenant_id)], ['Mama Cira'])


class BalanceTests(BuyerDetailsTestCase):
    def balance(self):
        db.session.expire_all()
        return db.session.get(Customer, self.saved.id).account_balance

    def test_create_refuses_one_and_saves_no_buyer(self):
        for value in (500, -20, '500', 'lots', True):
            with self.subTest(value=value):
                self.assert_field_refused(self.create(account_balance=value), 'account_balance', 'read_only')
        self.assertEqual(Customer.query.filter_by(tenant_id=self.tenant_id).count(), 1)

    def test_edit_refuses_one_and_changes_nothing(self):
        for value in (0, 499.99, '9000', 'lots', True):
            with self.subTest(value=value):
                self.assert_field_refused(self.edit(name='Changed', account_balance=value), 'account_balance', 'read_only')
        self.assertEqual((self.balance(), db.session.get(Customer, self.saved.id).name), (Decimal('500.00'), 'Mama Cira'))

    def test_the_balance_the_buyer_already_has_sets_nothing_so_the_rest_is_saved(self):
        """The app's form sends its read-only balance box back with every save."""
        for value in (500, 500.0, '500.00', None, ''):
            with self.subTest(value=value):
                self.assertEqual(self.edit(name=f'Cira {value}', account_balance=value).status_code, 200)
        created = self.create(account_balance=0)
        self.assertEqual((created.status_code, created.get_json()['account_balance']), (201, 0.0))
        self.assertEqual(self.balance(), Decimal('500.00'))
