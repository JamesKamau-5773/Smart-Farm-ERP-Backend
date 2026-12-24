"""What a delivery would cost, before it is saved (BR-064), and the rule for a buyer without a rate (BR-065)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app import db
from app.models.finance import Customer, Delivery
from app.models.user import Role
from tests.factories import make_tenant
from tests.test_single_deliveries import URL, DeliveryTestCase


class PreviewTests(DeliveryTestCase):
    def preview(self, customer=None, liters=5, headers=None, **query):
        return self.client.get(f'{URL}/preview', headers=headers or self.headers, query_string={
            'customer_id': (customer or self.cira).id, 'date': self.day.isoformat(), 'liters_delivered': liters, **query})

    def test_it_is_what_a_save_then_stores(self):
        self.cira.agreed_rate_per_liter = Decimal('62.50')
        db.session.commit()
        for customer, liters, kept in ((self.cira, 5, None), (self.cira, '5.5', '1.5'), (self.cira, 2, 2), (self.home, 3, None)):
            with self.subTest(customer=customer.name, liters=liters, kept=kept):
                own = {} if kept is None else {'personal_consumption_liters': kept}
                response = self.preview(customer, liters, **own)
                shown = response.get_json()
                self.assertEqual(response.status_code, 200, shown)
                saved = self.post_single(customer, liters, confirm_repeat=True, **own).get_json()
                same = ('date', 'liters_delivered', 'personal_consumption_liters', 'billable_liters', 'price_per_liter', 'amount')
                self.assertEqual({key: shown[key] for key in same}, {key: saved[key] for key in same})
                self.assertEqual(shown['new_balance'], float(self.balance(customer)))

    def test_the_answer_and_nothing_is_saved(self):
        response = self.preview(liters=2.5)
        self.assertEqual((response.status_code, response.get_json()), (200, {
            'customer_id': self.cira.id, 'date': self.day.isoformat(), 'liters_delivered': 2.5,
            'personal_consumption_liters': 0.0, 'billable_liters': 2.5, 'price_per_liter': 60.0, 'amount': 150.0,
            'current_balance': 100.0, 'new_balance': 250.0}))
        self.assertEqual((Delivery.query.count(), self.ledger(self.cira), self.balance(self.cira)), (0, [], Decimal('100.00')))

    def test_a_future_day_and_an_archived_buyer_are_answered_as_the_save_answers_them(self):
        self.assertEqual(self.preview(date=(self.day + timedelta(days=3)).isoformat()).status_code, 200)
        self.cira.status = Customer.INACTIVE  # archived: the save refuses a new delivery, so the preview does
        db.session.commit()
        refused = self.preview()
        self.assertEqual((refused.status_code, refused.get_json()['fields']), (400, {'customer_id': 'inactive'}))

    def test_refusals_name_the_field(self):
        stranger = self.buyer('Stranger', 50, tenant=make_tenant(name='Other Farm'))
        self.cira.agreed_rate_per_liter = Decimal('60.55')
        db.session.commit()
        for query, field, reason in (
            ({'customer_id': ''}, 'customer_id', 'required'), ({'date': ''}, 'date', 'required'),
            ({'date': 'today'}, 'date', 'invalid'), ({'liters_delivered': ''}, 'liters_delivered', 'required'),
            ({'liters_delivered': 'two'}, 'liters_delivered', 'invalid'),
            ({'liters_delivered': 0}, 'liters_delivered', 'must_be_positive'),
            ({'liters_delivered': '1.234'}, 'liters_delivered', 'too_many_decimals'),
            ({'liters_delivered': 99999999}, 'liters_delivered', 'too_large'),
            ({'liters_delivered': '2.5'}, 'liters_delivered', 'amount_not_exact'),
            ({'personal_consumption_liters': -1}, 'personal_consumption_liters', 'invalid'),
            ({'personal_consumption_liters': 6}, 'personal_consumption_liters', 'too_large'),
        ):
            with self.subTest(query=query):
                body = self.assert_refused(self.preview(**query), 400, 'VALIDATION_ERROR')
                self.assertEqual(body['fields'], {field: reason})
        self.assert_refused(self.preview(customer=stranger), 404, 'NOT_FOUND')

    def test_a_farm_hand_needs_the_finance_page_as_to_save(self):
        headers = self.get_auth_headers(Role.FARM_HAND)
        self.client.delete_cookie('access_token_cookie')
        self.assertEqual(self.preview(headers=headers).status_code, 403)
        self.auth_user.page_access = ['finance']
        db.session.commit()
        self.assertEqual(self.preview(headers=headers).status_code, 200)


class NoRateTests(DeliveryTestCase):
    def test_a_single_delivery_to_home_is_saved_as_the_bulk_route_saves_it(self):
        day_before = (self.day - timedelta(days=1)).isoformat()
        single = self.post_single(self.home, 2)
        self.assertEqual(single.status_code, 201, single.get_json())
        self.assertEqual(single.get_json()['amount'], 0.0)
        bulk = self.client.post(f'{URL}/batch', headers=self.headers, json={
            'delivery_date': day_before, 'rows': [{'customer_id': self.home.id, 'liters': 2}]})
        self.assertEqual(bulk.status_code, 201, bulk.get_json())
        rows = Delivery.query.filter_by(customer_id=self.home.id).all()
        columns = ('liters_delivered', 'personal_consumption_liters', 'billable_liters', 'price_per_liter', 'total_price')
        self.assertEqual([[getattr(row, column) for column in columns] for row in rows], [[2, 2, 0, 0, 0]] * 2)
        self.assertEqual(self.balance(self.home), Decimal('0.00'))
