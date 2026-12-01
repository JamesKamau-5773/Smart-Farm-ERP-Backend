"""GET and PATCH /api/buyers/<id> (also /api/finance/buyers/<id>), at the paths the frontend calls."""
from decimal import Decimal

from app import db
from app.models.finance import Buyer, BuyerAuditLog, SalesLedger
from app.models.user import Role
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_buyer, make_tenant


class BuyerGetTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.buyer = make_buyer(tenant=self.tenant, name='Brookside Collection', agreed_rate_per_liter=Decimal('55'))
        db.session.commit()

    def test_returns_the_same_object_as_the_list(self):
        listed = self.client.get('/api/buyers', headers=self.headers).get_json()
        for path in (f'/api/buyers/{self.buyer.id}', f'/api/finance/buyers/{self.buyer.id}'):
            response = self.client.get(path, headers=self.headers)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.get_json(), listed[0], path)

    def test_balance_comes_from_the_ledger(self):
        db.session.add(SalesLedger(tenant_id=self.tenant.id, buyer_id=self.buyer.id, date=farm_today(),
                                   liters_sold=Decimal('10'), price_per_liter=Decimal('55'),
                                   total_amount=Decimal('550'), total_cost=Decimal('550')))
        db.session.commit()
        body = self.client.get(f'/api/buyers/{self.buyer.id}', headers=self.headers).get_json()
        self.assertEqual(body['current_balance'], 550.0)
        self.assertEqual(body['payment_status'], 'UNPAID')

    def test_archived_buyer_is_still_readable(self):
        self.buyer.is_active = False
        db.session.commit()
        response = self.client.get(f'/api/buyers/{self.buyer.id}', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()['is_active'])

    def test_other_tenants_buyer_and_unknown_id_are_not_found(self):
        other = make_buyer(tenant=make_tenant(name='Other Farm'), name='Private Buyer')
        db.session.commit()
        for buyer_id in (other.id, 99999):
            response = self.client.get(f'/api/buyers/{buyer_id}', headers=self.headers)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.get_json(), {'code': 'NOT_FOUND', 'error': 'Buyer not found.'})

    def test_access_matches_the_list(self):
        # Same page and role rules as GET /buyers: a farm hand without the finance page gets neither.
        headers = self.get_auth_headers(Role.FARM_HAND)
        listed = self.client.get('/api/buyers', headers=headers)
        one = self.client.get(f'/api/buyers/{self.buyer.id}', headers=headers)
        self.assertEqual((one.status_code, one.get_json()), (listed.status_code, listed.get_json()))


class BuyerPatchTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.buyer = make_buyer(tenant=self.tenant, name='Brookside Collection', agreed_rate_per_liter=Decimal('55'))
        db.session.commit()

    def _patch(self, payload, buyer_id=None, headers=None):
        return self.client.patch(f'/api/buyers/{buyer_id or self.buyer.id}', json=payload,
                                 headers=headers or self.headers)

    def test_updates_details_with_frontend_aliases(self):
        response = self._patch({'name': 'Brookside Dairy', 'phone_number': '0712345678',
                                'type': 'Cooperative', 'rate_per_liter': 58})
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertEqual((body['name'], body['contact'], body['buyer_type'], body['rate_per_liter']),
                         ('Brookside Dairy', '0712345678', 'Cooperative', 58.0))
        self.assertEqual(body, self.client.get(f'/api/finance/buyers/{self.buyer.id}', headers=self.headers).get_json())

    def test_update_is_audited(self):
        self._patch({'rate_per_liter': 60})
        audit = BuyerAuditLog.query.filter_by(buyer_id=self.buyer.id, action='update').one()
        self.assertEqual(audit.previous_values['agreed_rate_per_liter'], 55.0)
        self.assertEqual(audit.new_values['agreed_rate_per_liter'], 60.0)
        self.assertEqual(audit.performed_by, self.auth_user.id)

    def test_creating_a_buyer_records_who_did_it(self):
        self.client.post('/api/buyers', json={'name': 'New Buyer', 'rate_per_liter': 50}, headers=self.headers)
        audit = BuyerAuditLog.query.filter_by(action='create').one()
        self.assertEqual(audit.performed_by, self.auth_user.id)

    def test_archive_and_restore(self):
        self.assertFalse(self._patch({'is_active': False}).get_json()['is_active'])
        self.assertTrue(self._patch({'is_active': True}).get_json()['is_active'])
        response = self._patch({'is_active': 'false'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')

    def test_balance_and_status_cannot_be_set(self):
        for field in ('balance', 'current_balance', 'payment_status'):
            response = self._patch({field: 0})
            self.assertEqual(response.status_code, 400, field)
            self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')

    def test_duplicate_name_is_a_conflict(self):
        make_buyer(tenant=self.tenant, name='Menengai Hotel')
        archived = make_buyer(tenant=self.tenant, name='Old Kiosk', is_active=False)
        db.session.commit()
        for name in ('Menengai Hotel', archived.name):
            response = self._patch({'name': name})
            self.assertEqual(response.status_code, 409, name)
            self.assertEqual(response.get_json()['code'], 'CONFLICT')
        self.assertEqual(db.session.get(Buyer, self.buyer.id).name, 'Brookside Collection')

    def test_invalid_values_are_validation_errors(self):
        for payload in ({'name': '  '}, {'rate_per_liter': 0}, {'rate_per_liter': 'abc'}):
            response = self._patch(payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertEqual(response.get_json()['code'], 'VALIDATION_ERROR')
        self.assertEqual(self._patch({}).status_code, 400)

    def test_other_tenants_buyer_is_not_found(self):
        other = make_buyer(tenant=make_tenant(name='Other Farm'), name='Private Buyer')
        db.session.commit()
        response = self._patch({'name': 'Mine now'}, buyer_id=other.id)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(db.session.get(Buyer, other.id).name, 'Private Buyer')

    def test_farm_hand_cannot_update(self):
        response = self._patch({'name': 'X'}, headers=self.get_auth_headers(Role.FARM_HAND))
        self.assertEqual(response.status_code, 403)
