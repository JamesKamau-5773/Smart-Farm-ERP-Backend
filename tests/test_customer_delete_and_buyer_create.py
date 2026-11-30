"""DELETE /api/customers/<id> (BR-007) and POST /api/buyers, at the paths the frontend calls."""
from app import db
from app.models.finance import Customer, Delivery, Transaction
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_customer, make_delivery, make_tenant


class CustomerDeleteTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)

    def test_customer_without_history_or_balance_is_deleted(self):
        customer = make_customer(tenant=self.tenant)
        db.session.commit()
        response = self.client.delete(f'/api/customers/{customer.id}', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual((body['id'], body['deleted']), (customer.id, True))
        self.assertIsNone(db.session.get(Customer, customer.id))

    def test_customer_with_history_is_kept_and_can_be_archived(self):
        customer = make_customer(tenant=self.tenant, name='Wanjiku Kiosk')
        make_delivery(tenant=self.tenant, customer=customer)
        db.session.commit()

        response = self.client.delete(f'/api/customers/{customer.id}', headers=self.headers)
        self.assertEqual(response.status_code, 409)
        body = response.get_json()
        self.assertEqual(body['code'], 'CUSTOMER_HAS_HISTORY')
        self.assertTrue(body['can_archive'])
        self.assertIn('Wanjiku Kiosk', body['error'])
        self.assertEqual(Delivery.query.filter_by(customer_id=customer.id).count(), 1)

        archived = self.client.patch(f'/api/customers/{customer.id}', json={'is_active': False}, headers=self.headers)
        self.assertEqual(archived.status_code, 200)
        self.assertFalse(archived.get_json()['is_active'])
        self.assertEqual(db.session.get(Customer, customer.id).status, 'Inactive')

    def test_customer_with_a_balance_is_kept(self):
        customer = make_customer(tenant=self.tenant, account_balance=3700)
        db.session.commit()
        response = self.client.delete(f'/api/customers/{customer.id}', headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['code'], 'CUSTOMER_HAS_BALANCE')
        self.assertIn('3,700.00', response.get_json()['error'])

    def test_other_tenants_customer_is_not_found(self):
        other = make_tenant(name='Other farm')
        customer = make_customer(tenant=other)
        db.session.commit()
        response = self.client.delete(f'/api/customers/{customer.id}', headers=self.headers)
        self.assertEqual(response.status_code, 404)
        self.assertIsNotNone(db.session.get(Customer, customer.id))

    def test_payment_history_alone_blocks_delete(self):
        customer = make_customer(tenant=self.tenant)
        db.session.flush()
        from app.models.finance import TransactionCategory, TransactionType
        db.session.add(Transaction(
            tenant_id=self.tenant.id, customer_id=customer.id, transaction_type=TransactionType.PAYMENT,
            category=TransactionCategory.PAYMENT, amount=100,
        ))
        db.session.commit()
        response = self.client.delete(f'/api/customers/{customer.id}', headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(Transaction.query.filter_by(customer_id=customer.id).count(), 1)


class BuyerCreateTestCase(BaseTestCase):

    def test_frontend_path_creates_a_buyer(self):
        headers = self.get_auth_headers(Role.FARMER)
        response = self.client.post('/api/buyers', json={
            'name': 'Brookside', 'contact': '0712000300', 'type': 'Company', 'rate_per_liter': 52, 'balance': 999,
        }, headers=headers)
        self.assertEqual(response.status_code, 201)
        body = response.get_json()
        self.assertEqual((body['name'], body['buyer_type'], body['agreed_rate_per_liter']), ('Brookside', 'Company', 52.0))
        # A client-sent balance is ignored; balances come from the ledger only.
        self.assertEqual(body['current_balance'], 0)

    def test_invalid_rate_is_a_validation_error(self):
        headers = self.get_auth_headers(Role.FARMER)
        response = self.client.post('/api/buyers', json={'name': 'Brookside', 'rate_per_liter': 0}, headers=headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')

    def test_farm_hand_cannot_create_buyers(self):
        headers = self.get_auth_headers(Role.FARM_HAND)
        response = self.client.post('/api/buyers', json={'name': 'Brookside', 'rate_per_liter': 52}, headers=headers)
        self.assertEqual(response.status_code, 403)
