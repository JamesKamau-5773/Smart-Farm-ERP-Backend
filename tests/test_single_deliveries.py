"""The single delivery routes (POST, PATCH, DELETE /api/finance/deliveries), answer by answer.

Written against the routes as they were before bulk deliveries shared their code: they pin that logging one
delivery at a time did not change, except that it now asks what the bulk route asks (SingleDeliveryQuestionTests).
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from app import db
from app.models.finance import Customer, Delivery, Transaction
from app.models.user import Role
from app.utils.clock import farm_timezone, farm_today
from tests.base import BaseTestCase
from tests.factories import make_cow, make_customer, make_milk_log, make_tenant

URL = '/api/finance/deliveries'


class DeliveryTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.owner = self.auth_user
        self.day = farm_today()
        self.cira = self.buyer('Mama Cira', 60, daily_contract_liters=2, account_balance=100)
        self.home = self.buyer('Home', 0)
        db.session.commit()

    def buyer(self, name, rate, tenant=None, **fields):
        number = Customer.query.count() + 1
        return make_customer(tenant=tenant or self.tenant, name=name, phone_number=f'07120001{number:02d}',
                             agreed_rate_per_liter=rate, **fields)

    def post_single(self, customer=None, liters=5, headers=None, **body):
        return self.client.post(URL, headers=headers or self.headers, json={
            'customer_id': (customer or self.cira).id, 'date': self.day.isoformat(), 'liters_delivered': liters, **body})

    def edit(self, delivery_id, **body):
        return self.client.patch(f'{URL}/{delivery_id}', headers=self.headers, json=body)

    def milk(self, liters, saleable=True):
        cow = make_cow(tenant=self.tenant, tag_number=f'COW-{liters}-{saleable}')
        make_milk_log(tenant=self.tenant, cow_id=cow.id, amount_liters=liters, is_saleable=saleable,
                      timestamp=datetime.combine(self.day, time(6), tzinfo=farm_timezone()))
        db.session.commit()

    def assert_refused(self, response, status, code):
        body = response.get_json()
        self.assertEqual((response.status_code, body['code']), (status, code), body)
        return body

    def balance(self, customer):
        db.session.expire_all()
        return db.session.get(Customer, customer.id).account_balance

    def ledger(self, customer):
        rows = Transaction.query.filter_by(tenant_id=self.tenant_id, customer_id=customer.id).order_by(Transaction.id)
        return [(row.transaction_type.name, row.category.name, row.amount, row.description, row.recorded_by)
                for row in rows]


class SingleDeliveryTests(DeliveryTestCase):
    def test_create(self):
        response = self.post_single(liters=5)
        body = response.get_json()
        self.assertEqual(response.status_code, 201, body)
        delivery_id = body.pop('id')
        self.assertEqual(body, {
            'liters_delivered': 5.0, 'personal_consumption_liters': 0.0, 'date': self.day.isoformat(),
            'billable_liters': 5.0, 'price_per_liter': 60.0, 'total_price': 300.0, 'amount': 300.0, 'notes': ''})
        self.assertEqual(self.balance(self.cira), Decimal('400.00'))
        self.assertEqual(self.ledger(self.cira), [
            ('DEBIT', 'MILK_SALE', Decimal('300.00'),
             f'Milk delivery on {self.day.isoformat()} (5L delivered, 5L billed)', self.owner.id)])
        listed = self.client.get(f'{URL}?customer_id={self.cira.id}', headers=self.headers).get_json()
        self.assertEqual([item['id'] for item in listed['items']], [delivery_id])

    def test_create_with_personal_consumption_and_notes(self):
        body = self.post_single(liters=5.5, personal_consumption_liters=1.5, notes='Evening').get_json()
        self.assertEqual((body['billable_liters'], body['total_price'], body['notes']), (4.0, 240.0, 'Evening'))
        self.assertEqual(self.ledger(self.cira)[0][3],
                         f'Milk delivery on {self.day.isoformat()} (5.5L delivered, 4.0L billed)')

    def test_every_delivery_returns_its_amount(self):
        day_before = (self.day - timedelta(days=1)).isoformat()
        created = [self.post_single(liters=3.5), self.post_single(liters=2, date=day_before, personal_consumption_liters=2)]
        listed = self.client.get(f'{URL}?customer_id={self.cira.id}', headers=self.headers).get_json()['items']
        edited = self.edit(listed[0]['id'], personal_consumption_liters=1).get_json()
        self.assertEqual([r.get_json()['amount'] for r in created], [210.0, 0.0])
        self.assertEqual([item['amount'] for item in listed], [210.0, 0.0])
        self.assertEqual((edited['amount'], edited['total_price']), (150.0, 150.0))

    def test_milk_not_recorded_and_a_future_day_are_accepted_an_archived_buyer_is_not(self):
        response = self.post_single(liters=5000, date=(self.day + timedelta(days=3)).isoformat() + 'T08:00')
        self.assertEqual(response.status_code, 201, response.get_json())
        self.cira.status = 'Inactive'  # archived (since 2026-12-23: no new deliveries)
        db.session.commit()
        refused = self.post_single(liters=5)
        self.assertEqual((refused.status_code, refused.get_json()['fields']), (400, {'customer_id': 'inactive'}))

    def test_refusals(self):
        stranger = self.buyer('Stranger', 50, tenant=make_tenant(name='Other Farm'))
        db.session.commit()
        numbers = 'customer_id, liters_delivered, and personal_consumption_liters must be valid numbers.'
        for body, status, code, message in (
            ({'customer_id': None}, 400, 'VALIDATION_ERROR', 'customer_id is required.'),
            ({'date': ''}, 400, 'VALIDATION_ERROR', 'date is required.'),
            ({'liters_delivered': None}, 400, 'VALIDATION_ERROR',
             'customer_id, date, and liters_delivered are required.'),
            ({'liters_delivered': 0}, 400, 'VALIDATION_ERROR', 'liters_delivered must be greater than 0.'),
            ({'liters_delivered': 'two'}, 400, 'VALIDATION_ERROR', numbers),
            ({'customer_id': 'x'}, 400, 'VALIDATION_ERROR', numbers),
            ({'personal_consumption_liters': -1}, 400, 'VALIDATION_ERROR',
             'personal_consumption_liters cannot be negative.'),
            ({'personal_consumption_liters': 9}, 400, 'VALIDATION_ERROR',
             'personal_consumption_liters cannot exceed liters_delivered.'),
            ({'date': 'today'}, 400, 'VALIDATION_ERROR', 'date must be in YYYY-MM-DD format.'),
            ({'customer_id': stranger.id}, 404, 'NOT_FOUND', 'Customer not found.'),
        ):
            with self.subTest(body=body):
                response = self.post_single(**body)
                self.assertEqual(response.status_code, status, response.get_json())
                self.assertEqual(response.get_json(), {'code': code, 'error': message})
        empty = self.client.post(URL, headers=self.headers, json={})
        self.assertEqual((empty.status_code, empty.get_json()['error']), (400, 'Invalid JSON payload.'))
        self.assertEqual((Delivery.query.filter_by(tenant_id=self.tenant_id).count(), self.ledger(self.cira)), (0, []))

    def test_home_is_saved_as_the_farms_own_milk(self):
        body = self.post_single(self.home, 2, personal_consumption_liters=2).get_json()
        self.assertEqual((body['billable_liters'], body['price_per_liter'], body['total_price']), (0.0, 0.0, 0.0))
        self.assertEqual(self.ledger(self.home), [
            ('DEBIT', 'MILK_SALE', Decimal('0.00'),
             f'Milk delivery on {self.day.isoformat()} (2L delivered, 0L billed)', self.owner.id)])

    def test_edit(self):
        delivery_id = self.post_single(liters=5).get_json()['id']
        response = self.client.patch(f'{URL}/{delivery_id}', headers=self.headers, json={'liters_delivered': 3})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual((response.get_json()['liters_delivered'], response.get_json()['total_price']), (3.0, 180.0))
        self.assertEqual(self.balance(self.cira), Decimal('280.00'))
        self.assertEqual(self.ledger(self.cira)[1:], [
            ('CREDIT', 'MILK_SALE', Decimal('120.00'),
             f'Adjustment for delivery #{delivery_id} on {self.day.isoformat()}', self.owner.id)])
        refused = self.client.patch(f'{URL}/{delivery_id}', headers=self.headers, json={'liters_delivered': 0})
        self.assertEqual((refused.status_code, refused.get_json()),
                         (400, {'code': 'VALIDATION_ERROR', 'error': 'liters_delivered must be greater than 0.'}))
        self.assertEqual(self.client.patch(f'{URL}/999', headers=self.headers, json={'notes': 'x'}).status_code, 404)

    def test_delete(self):
        delivery_id = self.post_single(liters=5).get_json()['id']
        response = self.client.delete(f'{URL}/{delivery_id}', headers=self.headers)
        self.assertEqual((response.status_code, response.get_json()),
                         (200, {'message': 'Delivery deleted and financial records reversed successfully.'}))
        self.assertEqual(self.balance(self.cira), Decimal('100.00'))
        self.assertEqual(self.ledger(self.cira)[1:], [
            ('CREDIT', 'MILK_SALE', Decimal('300.00'),
             f'Reversal for deleted delivery #{delivery_id} on {self.day.isoformat()}', self.owner.id)])
        self.assertEqual(self.client.delete(f'{URL}/{delivery_id}', headers=self.headers).status_code, 404)

    def test_a_farm_hand_needs_the_finance_page(self):
        headers = self.get_auth_headers(Role.FARM_HAND)
        self.client.delete_cookie('access_token_cookie')
        self.assertEqual(self.post_single(headers=headers).status_code, 403)
        self.auth_user.page_access = ['finance']
        db.session.commit()
        self.assertEqual(self.post_single(headers=headers).status_code, 201)


class SingleDeliveryQuestionTests(DeliveryTestCase):
    """The bulk route's questions (app/services/delivery_confirmation.py), for one buyer."""

    def asked(self, response):
        return self.assert_refused(response, 409, 'CONFIRMATION_REQUIRED')['details']

    def repeat_of(self, *deliveries):
        return [{'customer_id': self.cira.id, 'name': 'Mama Cira', 'already_liters': float(sum(l for _, l in deliveries)),
                 'already_delivered': [{'id': i, 'liters': float(l)} for i, l in deliveries]}]

    def test_a_second_delivery_that_day_asks_first_and_saves_once_confirmed(self):
        first = self.post_single(liters=2).get_json()['id']
        expected = {'reasons': ['repeat'], 'repeat': self.repeat_of((first, 2)), 'over_available': None}
        self.assertEqual(self.asked(self.post_single(liters=2)), expected)
        self.assertEqual(self.asked(self.post_single(liters=2, confirm_repeat='true')), expected)  # only a JSON true
        self.assertEqual(self.asked(self.post_single(liters=2, confirm_over_available=True)), expected)
        self.assertEqual(self.balance(self.cira), Decimal('220.00'))
        self.assertEqual(self.post_single(liters=2, confirm_repeat=True).status_code, 201)
        self.assertEqual(self.balance(self.cira), Decimal('340.00'))
        self.assertEqual(len(self.ledger(self.cira)), 2)

    def test_more_than_the_milk_available_asks_first(self):
        self.milk(24)
        over = {'reasons': ['over_available'], 'repeat': [],
                'over_available': {'available_liters': 24.0, 'day_liters': 500.0}}
        self.assertEqual(self.asked(self.post_single(liters=500)), over)
        self.assertEqual((Delivery.query.count(), self.ledger(self.cira)), (0, []))
        self.assertEqual(self.post_single(liters=24).status_code, 201)  # exactly the milk available
        self.assertEqual(self.asked(self.post_single(liters=1))['reasons'], ['repeat', 'over_available'])
        self.assertEqual(
            self.post_single(liters=1, confirm_repeat=True, confirm_over_available=True).status_code, 201)

    def test_the_bulk_route_gives_the_same_answer(self):
        self.milk(24)
        self.post_single(liters=3)
        for confirmed in ({}, {'confirm_repeat': True}, {'confirm_over_available': True}):
            with self.subTest(confirmed=confirmed):
                row = {'customer_id': self.cira.id, 'liters': 500, 'confirm_repeat': confirmed.get('confirm_repeat')}
                bulk = self.client.post(f'{URL}/batch', headers=self.headers, json={
                    'delivery_date': self.day.isoformat(), 'rows': [row],
                    'confirm_over_available': confirmed.get('confirm_over_available')})
                single = self.post_single(liters=500, **confirmed)
                self.assertEqual((single.status_code, single.get_json()), (bulk.status_code, bulk.get_json()))
                self.assertEqual(single.status_code, 409)

    def test_something_to_correct_comes_before_the_questions(self):
        self.post_single(liters=2)
        self.assert_refused(self.post_single(liters=0), 400, 'VALIDATION_ERROR')

    def test_the_same_key_works_for_the_confirmed_request(self):
        self.post_single(liters=2)
        headers = {**self.headers, 'Idempotency-Key': 'k1'}
        self.asked(self.post_single(liters=2, headers=headers))
        confirmed = [self.post_single(liters=2, headers=headers, confirm_repeat=True) for _ in range(2)]
        self.assertEqual([r.status_code for r in confirmed], [201, 201])
        self.assertEqual(confirmed[0].get_json(), confirmed[1].get_json())
        self.assertEqual(Delivery.query.count(), 2)

    def test_an_edit_of_the_litres_asks_without_counting_the_delivery_itself(self):
        self.milk(24)
        delivery_id = self.post_single(liters=20).get_json()['id']
        self.assertEqual(self.edit(delivery_id, liters_delivered=24).status_code, 200)
        self.assertEqual(self.asked(self.edit(delivery_id, liters_delivered=25)), {
            'reasons': ['over_available'], 'repeat': [],
            'over_available': {'available_liters': 24.0, 'day_liters': 25.0}})
        self.assertEqual(self.balance(self.cira), Decimal('1540.00'))
        self.assertEqual(
            self.edit(delivery_id, liters_delivered=25, confirm_over_available=True).status_code, 200)
        self.assertEqual(self.balance(self.cira), Decimal('1600.00'))

    def test_moving_a_delivery_to_a_day_that_has_one_asks(self):
        self.milk(24)
        today = self.post_single(liters=20).get_json()['id']
        yesterday = (self.day - timedelta(days=1)).isoformat()
        moved = self.post_single(liters=5, date=yesterday).get_json()['id']
        self.assertEqual(self.asked(self.edit(moved, date=self.day.isoformat())), {
            'reasons': ['repeat', 'over_available'], 'repeat': self.repeat_of((today, 20)),
            'over_available': {'available_liters': 24.0, 'day_liters': 25.0}})
        self.assertEqual(db.session.get(Delivery, moved).date.isoformat(), yesterday)
        saved = self.edit(moved, date=self.day.isoformat(), confirm_repeat=True, confirm_over_available=True)
        self.assertEqual((saved.status_code, saved.get_json()['date']), (200, self.day.isoformat()))

    def test_an_edit_that_keeps_the_day_and_the_litres_never_asks(self):
        self.milk(1)
        self.post_single(liters=2, confirm_over_available=True)
        second = self.post_single(liters=2, confirm_repeat=True, confirm_over_available=True).get_json()['id']
        # The app's form sends every field, changed or not.
        response = self.edit(second, customer_id=self.cira.id, date=self.day.isoformat(), liters_delivered=2,
                             personal_consumption_liters=1, notes='Evening')
        self.assertEqual((response.status_code, response.get_json()['amount']), (200, 60.0), response.get_json())


class SingleDeliveryFormTests(DeliveryTestCase):
    def form(self, headers=None, **query):
        query = {'customer_id': self.cira.id, 'date': self.day.isoformat(), **query}
        return self.client.get(f'{URL}/form', headers=headers or self.headers, query_string=query)

    def test_the_form_is_the_buyers_line_of_the_bulk_form(self):
        self.milk(24)
        single = self.post_single(liters=3).get_json()['id']
        body = self.form().get_json()
        self.assertEqual(body, {
            'date': self.day.isoformat(), 'available_liters': 24.0, 'delivered_liters': 3.0,
            'buyer': {'customer_id': self.cira.id, 'name': 'Mama Cira', 'usual_liters': 2.0,
                      'already_delivered': [{'id': single, 'liters': 3.0}]}})
        bulk = self.client.get(f'{URL}/batch?date={self.day.isoformat()}', headers=self.headers).get_json()
        self.assertIn(body['buyer'], bulk['buyers'])

    def test_a_day_without_deliveries_and_a_buyer_without_usual_litres(self):
        tomorrow = (self.day + timedelta(days=1)).isoformat()  # the single route accepts a future day
        body = self.form(customer_id=self.home.id, date=tomorrow).get_json()
        self.assertEqual(body['buyer'], {'customer_id': self.home.id, 'name': 'Home', 'usual_liters': None,
                                         'already_delivered': []})
        self.assertIsNone(body['available_liters'])

    def test_refusals(self):
        stranger = self.buyer('Stranger', 50, tenant=make_tenant(name='Other Farm'))
        db.session.commit()
        self.assert_refused(self.form(customer_id=stranger.id), 404, 'NOT_FOUND')
        for query, fields in (({'date': ''}, {'date': 'required'}), ({'date': 'today'}, {'date': 'invalid'}),
                              ({'customer_id': ''}, {'customer_id': 'required'}),
                              ({'customer_id': 'x'}, {'customer_id': 'invalid'})):
            with self.subTest(query=query):
                self.assertEqual(self.assert_refused(self.form(**query), 400, 'VALIDATION_ERROR')['fields'], fields)
        headers = self.get_auth_headers(Role.FARM_HAND)
        self.client.delete_cookie('access_token_cookie')
        self.assertEqual(self.form(headers=headers).status_code, 403)  # needs the finance page
