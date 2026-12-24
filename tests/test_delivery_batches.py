"""Bulk deliveries (/api/finance/deliveries/batch): another way to log what the single routes log."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

from app import db
from app.models.finance import Customer, Delivery, SalesLedger, Transaction
from app.models.idempotency import IdempotencyRecord
from app.models.user import Role
from app.repositories.customer_repo import CustomerRepository
from tests.factories import make_buyer, make_tenant
from tests.test_single_deliveries import URL as SINGLE, DeliveryTestCase

URL = '/api/finance/deliveries/batch'


class BatchTestCase(DeliveryTestCase):
    def setUp(self):
        super().setUp()
        self.gerald = self.buyer('St Gerald', 55)
        db.session.commit()

    def form(self, day=None, headers=None):
        return self.client.get(URL, headers=headers or self.headers,
                               query_string={'date': (day or self.day).isoformat()})

    def row(self, customer, liters, **fields):
        return {'customer_id': customer.id, 'liters': liters, **fields}

    def save(self, *rows, key=None, client=None, **body):
        headers = {**self.headers, **({'Idempotency-Key': key} if key else {})}
        return (client or self.client).post(URL, headers=headers, json={
            'delivery_date': self.day.isoformat(), 'rows': list(rows), **body})

    def saved(self, *rows, **body):
        response = self.save(*rows, **body)
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def everything(self):
        """Every row a batch may write to."""
        db.session.rollback()
        db.session.expire_all()
        return [[{c.name: getattr(row, c.name) for c in model.__table__.columns if c.name != 'updated_at'}
                 for row in model.query.order_by(model.id)] for model in (Customer, Delivery, Transaction)]


class BatchFormTests(BatchTestCase):
    def test_the_form(self):
        self.buyer('Archived', 60, status='Inactive')
        self.buyer('Not ours', 60, tenant=make_tenant(name='Other Farm'))
        single = self.post_single(liters=3).get_json()['id']
        response = self.form()
        self.assertEqual((response.status_code, response.get_json()), (200, {
            'date': self.day.isoformat(), 'available_liters': None, 'delivered_liters': 3.0,
            'buyers': [
                {'customer_id': self.home.id, 'name': 'Home', 'usual_liters': None, 'already_delivered': []},
                {'customer_id': self.cira.id, 'name': 'Mama Cira', 'usual_liters': 2.0,
                 'already_delivered': [{'id': single, 'liters': 3.0}]},
                {'customer_id': self.gerald.id, 'name': 'St Gerald', 'usual_liters': None, 'already_delivered': []},
            ]}))

    def test_available_milk_is_the_saleable_milk_not_already_sold_or_fed(self):
        self.milk(20)
        self.milk(4, saleable=False)
        coop = make_buyer(tenant=self.tenant)
        db.session.add(SalesLedger(tenant_id=self.tenant_id, buyer_id=coop.id, date=self.day, liters_sold=5))
        db.session.commit()
        self.post_single(liters=3)
        body = self.form().get_json()
        self.assertEqual((body['available_liters'], body['delivered_liters']), (15.0, 3.0))
        yesterday = self.form(self.day - timedelta(days=1)).get_json()
        self.assertEqual((yesterday['available_liters'], yesterday['delivered_liters']), (None, 0.0))

    def test_milk_that_may_not_be_sold_is_none_available_not_unknown(self):
        self.milk(4, saleable=False)
        self.assertEqual(self.form().get_json()['available_liters'], 0.0)

    def test_a_date_is_needed(self):
        for query, reason in (({}, 'required'), ({'date': 'x'}, 'invalid'),
                              ({'date': (self.day + timedelta(days=1)).isoformat()}, 'in_future')):
            body = self.assert_refused(self.client.get(URL, headers=self.headers, query_string=query),
                                       400, 'VALIDATION_ERROR')
            self.assertEqual(body['fields'], {'date': reason})


class BatchSaveTests(BatchTestCase):
    def test_the_same_as_the_deliveries_saved_one_by_one(self):
        start = self.everything()
        batch = self.saved(self.row(self.gerald, 5.5), self.row(self.cira, 2), self.row(self.home, 1))
        bulk = self.everything()
        self.assertEqual(batch, {
            'delivery_date': self.day.isoformat(),
            'deliveries': [
                {'id': bulk[1][0]['id'], 'customer_id': self.gerald.id, 'name': 'St Gerald', 'liters': 5.5,
                 'amount': 302.5, 'new_balance': 302.5},
                {'id': bulk[1][1]['id'], 'customer_id': self.cira.id, 'name': 'Mama Cira', 'liters': 2.0,
                 'amount': 120.0, 'new_balance': 220.0},
                {'id': bulk[1][2]['id'], 'customer_id': self.home.id, 'name': 'Home', 'liters': 1.0,
                 'amount': 0.0, 'new_balance': 0.0}],
            'totals': {'deliveries': 3, 'liters': 8.5, 'amount': 422.5}})

        for model in (Transaction, Delivery):
            model.query.delete()
        for customer, balance in ((self.cira, 100), (self.gerald, 0)):
            db.session.get(Customer, customer.id).account_balance = balance
        db.session.commit()
        self.assertEqual(self.everything(), start)
        self.assertEqual(self.post_single(self.gerald, 5.5).status_code, 201)
        self.assertEqual(self.post_single(self.cira, 2).status_code, 201)
        self.assertEqual(self.post_single(self.home, 1, personal_consumption_liters=1).status_code, 201)
        per_row = {'id', 'created_at', 'timestamp'}
        without = lambda tables: [[{k: v for k, v in row.items() if k not in per_row} for row in rows] for rows in tables]
        self.assertEqual(without(bulk), without(self.everything()))

    def test_a_bulk_delivery_is_listed_edited_and_deleted_like_any_other(self):
        delivery = self.saved(self.row(self.cira, 2), self.row(self.gerald, 1))['deliveries'][0]
        listed = self.client.get(f'{SINGLE}?customer_id={self.cira.id}', headers=self.headers).get_json()['items']
        self.assertEqual([item['id'] for item in listed], [delivery['id']])
        edited = self.client.patch(f"{SINGLE}/{delivery['id']}", headers=self.headers, json={'liters_delivered': 3})
        self.assertEqual((edited.status_code, self.balance(self.cira)), (200, Decimal('280.00')))
        deleted = self.client.delete(f"{SINGLE}/{delivery['id']}", headers=self.headers)
        self.assertEqual((deleted.status_code, self.balance(self.cira)), (200, Decimal('100.00')))

    def test_a_farm_hand_needs_the_finance_page_as_for_a_single_delivery(self):
        self.headers = self.get_auth_headers(Role.FARM_HAND)
        self.client.delete_cookie('access_token_cookie')
        self.assertEqual((self.form().status_code, self.save(self.row(self.cira, 2)).status_code), (403, 403))
        self.auth_user.page_access = ['finance']
        db.session.commit()
        self.assertEqual((self.form().status_code, self.save(self.row(self.cira, 2)).status_code), (200, 201))


class BatchRefusalTests(BatchTestCase):
    def test_every_bad_row_is_listed_and_nothing_is_saved(self):
        stranger = self.buyer('Stranger', 50, tenant=make_tenant(name='Other Farm'))
        archived = self.buyer('Archived', 60, status='Inactive')
        odd = self.buyer('Odd rate', Decimal('45.55'))
        more = [self.buyer(f'Buyer {n}', 60) for n in range(7)]
        db.session.commit()
        before = self.everything()
        bad_liters = ((None, 'required'), (0, 'must_be_positive'), (-1, 'must_be_positive'), ('two', 'invalid'),
                      ('NaN', 'invalid'), (True, 'invalid'), (10 ** 9, 'too_large'))
        response = self.save(
            self.row(self.gerald, 4),
            *[self.row(customer, liters) for customer, (liters, _) in zip(more, bad_liters)],
            {'customer_id': self.home.id}, self.row(self.cira, 2), self.row(self.cira, 2),
            self.row(stranger, 2), self.row(archived, 2), {'customer_id': 99999999999, 'liters': 1}, {'liters': 1},
            {'customer_id': 'x', 'liters': 1}, 'row', self.row(odd, 1.25))
        body = self.assert_refused(response, 400, 'VALIDATION_ERROR')
        self.assertCountEqual([tuple(row.values()) for row in body['details']['rows']], [
            *[(customer.id, 'liters', reason) for customer, (_, reason) in zip(more, bad_liters)],
            (self.home.id, 'liters', 'required'), (self.cira.id, 'customer_id', 'duplicate'),
            (stranger.id, 'customer_id', 'not_found'), (archived.id, 'customer_id', 'inactive'),
            (99999999999, 'customer_id', 'not_found'), (None, 'customer_id', 'required'),
            ('x', 'customer_id', 'invalid'), (None, 'row', 'invalid'), (odd.id, 'liters', 'amount_not_exact')])
        self.assertEqual(list(body['details']['rows'][0]), ['customer_id', 'field', 'reason'])
        self.assertEqual(self.everything(), before)

    def test_more_than_two_decimals(self):
        body = self.assert_refused(self.save(self.row(self.cira, 2.555)), 400, 'VALIDATION_ERROR')
        self.assertEqual(body['details']['rows'],
                         [{'customer_id': self.cira.id, 'field': 'liters', 'reason': 'too_many_decimals'}])

    def test_no_rows_and_a_wrong_date(self):
        for body, fields in (({'rows': []}, {'rows': 'required'}), ({'rows': None}, {'rows': 'required'}),
                             ({'rows': 'x'}, {'rows': 'invalid'}),
                             ({'delivery_date': None}, {'delivery_date': 'required'}),
                             ({'delivery_date': 'x'}, {'delivery_date': 'invalid'}),
                             ({'delivery_date': (self.day + timedelta(days=1)).isoformat()},
                              {'delivery_date': 'in_future'})):
            with self.subTest(body=body):
                answer = self.assert_refused(self.save(self.row(self.cira, 2), **body), 400, 'VALIDATION_ERROR')
                self.assertEqual((answer['fields'], answer['details']['rows']), (fields, []))
        self.assertEqual(self.client.post(URL, headers=self.headers, json=['x']).status_code, 400)
        self.assertEqual(Delivery.query.filter_by(tenant_id=self.tenant_id).count(), 0)


class BatchConfirmationTests(BatchTestCase):
    def test_repeats_and_too_much_milk_are_asked_together_and_saved_once_confirmed(self):
        self.milk(10)
        first = self.post_single(liters=3).get_json()['id']
        second = self.post_single(liters=1, confirm_repeat=True).get_json()['id']
        before = self.everything()
        rows = [self.row(self.cira, 2), self.row(self.gerald, 6)]
        body = self.assert_refused(self.save(*rows, key='k1'), 409, 'CONFIRMATION_REQUIRED')
        repeat = [{'customer_id': self.cira.id, 'name': 'Mama Cira', 'already_liters': 4.0,
                   'already_delivered': [{'id': first, 'liters': 3.0}, {'id': second, 'liters': 1.0}]}]
        over = {'available_liters': 10.0, 'day_liters': 12.0}
        self.assertEqual(body['details'],
                         {'reasons': ['repeat', 'over_available'], 'repeat': repeat, 'over_available': over})
        self.assertEqual(self.everything(), before)

        rows[0]['confirm_repeat'] = True
        body = self.assert_refused(self.save(*rows), 409, 'CONFIRMATION_REQUIRED')
        self.assertEqual(body['details'], {'reasons': ['over_available'], 'repeat': [], 'over_available': over})
        rows[0]['confirm_repeat'] = 'true'  # only a JSON true confirms
        body = self.assert_refused(self.save(*rows, confirm_over_available=True), 409, 'CONFIRMATION_REQUIRED')
        self.assertEqual(body['details'], {'reasons': ['repeat'], 'repeat': repeat, 'over_available': None})
        self.assertEqual(self.everything(), before)

        rows[0]['confirm_repeat'] = True
        self.saved(*rows, confirm_over_available=True, key='k1')  # a refusal does not use the key up
        self.assertEqual(self.balance(self.cira), Decimal('460.00'))

    def test_exactly_the_milk_available_and_unknown_milk_are_not_questions(self):
        self.saved(self.row(self.cira, 5000))
        Delivery.query.delete()
        self.milk(10)
        self.saved(self.row(self.cira, 4), self.row(self.gerald, 6))

    def test_a_delivery_on_another_day_is_not_a_repeat(self):
        self.post_single(date=(self.day - timedelta(days=1)).isoformat())
        self.saved(self.row(self.cira, 2))


class BatchTogetherTests(BatchTestCase):
    def together(self, *requests):
        """Runs the requests at once; the batches reach their locks together."""
        batches = sum(1 for request in requests if request.__name__ != 'single')
        barrier, lock = threading.Barrier(batches), CustomerRepository.lock_many

        def waiting(*args, **kwargs):
            barrier.wait(timeout=10)
            return lock(*args, **kwargs)

        CustomerRepository.lock_many = staticmethod(waiting)
        try:
            with ThreadPoolExecutor(max_workers=len(requests)) as pool:
                return [future.result(timeout=30) for future in [pool.submit(request) for request in requests]]
        finally:
            CustomerRepository.lock_many = staticmethod(lock)

    def test_two_identical_batches_save_one_set(self):
        rows = [self.row(self.cira, 2), self.row(self.gerald, 1)]
        batch = lambda: self.save(*rows, client=self.app.test_client()).status_code
        self.assertEqual(sorted(self.together(batch, batch)), [201, 409])
        self.assertEqual(Delivery.query.filter_by(tenant_id=self.tenant_id).count(), 2)
        self.assertEqual((self.balance(self.cira), self.balance(self.gerald)), (Decimal('220.00'), Decimal('55.00')))

    def test_batches_in_opposite_order_and_a_single_one_keep_the_balance_right(self):
        rows = [self.row(self.cira, 2, confirm_repeat=True), self.row(self.gerald, 1, confirm_repeat=True)]
        forward = lambda: self.save(*rows, client=self.app.test_client()).status_code
        backward = lambda: self.save(*reversed(rows), client=self.app.test_client()).status_code

        def single():
            return self.app.test_client().post(SINGLE, headers=self.headers, json={
                'customer_id': self.cira.id, 'date': self.day.isoformat(), 'liters_delivered': 1,
                'confirm_repeat': True}).status_code

        self.assertEqual(self.together(forward, backward, single), [201, 201, 201])
        self.assertEqual((self.balance(self.cira), self.balance(self.gerald)), (Decimal('400.00'), Decimal('110.00')))

    def test_two_batches_cannot_both_take_the_last_milk(self):
        self.milk(10)
        ciras, geralds = self.row(self.cira, 6), self.row(self.gerald, 6)
        one = lambda: self.save(ciras, client=self.app.test_client()).status_code
        other = lambda: self.save(geralds, client=self.app.test_client()).status_code
        self.assertEqual(sorted(self.together(one, other)), [201, 409])

    def test_a_single_delivery_and_a_batch_cannot_both_take_the_last_milk(self):
        self.milk(10)
        geralds = self.row(self.gerald, 6)
        ciras = {'customer_id': self.cira.id, 'date': self.day.isoformat(), 'liters_delivered': 6}
        batch = lambda: self.save(geralds, client=self.app.test_client()).status_code

        def single():
            return self.app.test_client().post(SINGLE, headers=self.headers, json=ciras).status_code

        self.assertEqual(sorted(self.together(batch, single)), [201, 409])

    def test_the_same_key_replays_the_answer(self):
        first = self.save(self.row(self.cira, 2), key='k1')
        again = self.save(self.row(self.cira, 2), key='k1')
        self.assertEqual((again.status_code, again.get_json(), again.headers['Idempotency-Replayed']),
                         (201, first.get_json(), 'true'))
        self.assertEqual(Delivery.query.filter_by(tenant_id=self.tenant_id).count(), 1)
        self.assertEqual(IdempotencyRecord.query.filter_by(tenant_id=self.tenant_id).count(), 1)
