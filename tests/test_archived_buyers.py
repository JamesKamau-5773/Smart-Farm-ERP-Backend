"""BR-039: archived buyers can be listed again (GET /api/buyers?status=) and restored with PATCH."""
from app import db
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_buyer, make_tenant


class ArchivedBuyersTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        self.active = make_buyer(tenant=self.tenant, name='Brookside Collection')
        self.archived = make_buyer(tenant=self.tenant, name='Menengai Hills Hotel')
        other = make_tenant(name='Other Farm')
        make_buyer(tenant=other, name='Not Ours', is_active=False)
        db.session.commit()
        archive = self.client.patch(f'/api/buyers/{self.archived.id}', headers=self.headers, json={'is_active': False})
        self.assertEqual(archive.status_code, 200, archive.get_json())

    def _list(self, path='/api/buyers', **query):
        response = self.client.get(path, headers=self.headers, query_string=query)
        self.assertEqual(response.status_code, 200, response.get_json())
        return [(buyer['name'], buyer['is_active']) for buyer in response.get_json()]

    def test_status_picks_active_archived_or_all(self):
        self.assertEqual(self._list(), [('Brookside Collection', True)])
        self.assertEqual(self._list(status='active'), [('Brookside Collection', True)])
        self.assertEqual(self._list(status='archived'), [('Menengai Hills Hotel', False)])
        self.assertEqual(self._list(status='ALL'), [('Brookside Collection', True), ('Menengai Hills Hotel', False)])
        self.assertEqual(self._list('/api/finance/buyers', status='archived'), [('Menengai Hills Hotel', False)])

    def test_an_unknown_status_is_refused(self):
        response = self.client.get('/api/buyers', headers=self.headers, query_string={'status': 'deleted'})
        body = response.get_json()
        self.assertEqual((response.status_code, body['code'], body['fields']), (400, 'VALIDATION_ERROR', {'status': 'invalid'}))

    def test_restore_is_patch_and_the_archived_name_stays_taken(self):
        taken = self.client.post('/api/buyers', headers=self.headers,
                                 json={'name': 'Menengai Hills Hotel', 'agreed_rate_per_liter': 55})
        self.assertEqual(taken.status_code, 409)
        restored = self.client.patch(f'/api/buyers/{self.archived.id}', headers=self.headers, json={'is_active': True})
        self.assertEqual((restored.status_code, restored.get_json()['is_active']), (200, True))
        self.assertEqual(self._list(), [('Brookside Collection', True), ('Menengai Hills Hotel', True)])

    def test_restoring_follows_the_patch_permission(self):
        hand = self.get_auth_headers(Role.FARM_HAND)
        refused = self.client.patch(f'/api/buyers/{self.archived.id}', headers=hand, json={'is_active': True})
        self.assertEqual(refused.status_code, 403)
        # As for any PATCH of a buyer: an explicit grant of the page passes (role_required's rule).
        self.auth_user.page_access = ['finance']
        db.session.commit()
        granted = self.client.patch(f'/api/buyers/{self.archived.id}', headers=hand, json={'is_active': True})
        self.assertEqual(granted.status_code, 200, granted.get_json())
