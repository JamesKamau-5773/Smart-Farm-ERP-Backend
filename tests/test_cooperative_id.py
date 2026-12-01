"""cooperative_id / cooperative_name are set only for cooperative tenants (tenant_type tells them apart)."""
from flask_jwt_extended import decode_token

from app import db
from app.models.user import Role
from app.utils.jwt_payload import public_tenant_id
from tests.base import BaseTestCase
from tests.factories import make_farm, make_tenant


class CooperativeIdTestCase(BaseTestCase):

    def _session(self, tenant, username):
        self.create_user(username=username, password='password', role=Role.FARMER, tenant=tenant)
        client = self.app.test_client(use_cookies=False)
        login = client.post('/api/auth/login', json={'username': username, 'password': 'password'})
        self.assertEqual(login.status_code, 200, login.get_json())
        body = login.get_json()
        headers = {'Authorization': f"Bearer {body['access_token']}"}
        return client, body, headers

    def test_single_farm_has_no_cooperative_id_anywhere(self):
        client, login, headers = self._session(self.tenant, 'single_owner')
        claims = decode_token(login['access_token'])
        me = client.get('/api/auth/me', headers=headers).get_json()
        profile = client.get('/api/tenant/profile', headers=headers).get_json()
        for where, body in (('login', login), ('claims', claims), ('me', me), ('tenant profile', profile)):
            self.assertEqual(body['tenant_type'], 'single', where)
            self.assertEqual(body['tenant_id'], public_tenant_id(self.tenant.id), where)
            self.assertIsNone(body['cooperative_id'], where)
            self.assertIsNone(body['cooperative_name'], where)

    def test_cooperative_has_its_id_and_name(self):
        coop = make_tenant(name='Maziwa Cooperative', tenant_type='cooperative')
        make_farm(tenant=coop, name='Coop Farm')
        db.session.commit()
        client, login, headers = self._session(coop, 'coop_owner')
        claims = decode_token(login['access_token'])
        me = client.get('/api/auth/me', headers=headers).get_json()
        profile = client.get('/api/tenant/profile', headers=headers).get_json()
        for where, body in (('login', login), ('claims', claims), ('me', me), ('tenant profile', profile)):
            self.assertEqual(body['tenant_type'], 'cooperative', where)
            self.assertEqual(body['cooperative_id'], public_tenant_id(coop.id), where)
            self.assertEqual(body['cooperative_name'], 'Maziwa Cooperative', where)

    def test_member_invite_from_a_single_farm_has_no_cooperative_id(self):
        _, _, headers = self._session(self.tenant, 'inviting_owner')
        response = self.app.test_client(use_cookies=False).post(
            '/api/tenant/members/invite', headers=headers,
            json={'full_name': 'New Hand', 'phone_number': '0712345670', 'role': Role.FARM_HAND})
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertIsNone(response.get_json()['cooperative_id'])
        self.assertIsNone(response.get_json()['cooperative_name'])
