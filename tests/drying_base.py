"""Cows and milk for the drying tests."""
from datetime import timedelta

from app import db
from app.models.supply import MilkLog, MilkSession
from app.models.user import Role
from app.utils.clock import farm_timestamp_for, farm_today, utc_now
from tests.base import BaseTestCase
from tests.factories import make_cow


class DryingTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(role=Role.FARMER)
        self.owner = self.auth_user
        self.today = farm_today()

    def day(self, offset):
        return self.today + timedelta(days=offset)

    def milking(self, tag, *, tenant=None, **fields):
        """A cow in milk the farm has known for a year."""
        fields = {'status': 'Lactating', 'last_calving_date': self.day(-250),
                  'created_at': utc_now() - timedelta(days=365), **fields}
        return make_cow(tenant=tenant or self.tenant, tag_number=tag, **fields)

    def pregnant(self, tag, calves_in, **fields):
        """In milk and pregnant; with the default setting she is due to dry at ``calves_in - 60`` days."""
        due = None if calves_in is None else self.day(calves_in)
        return self.milking(tag, pregnancy_status='Pregnant', due_date=due, **fields)

    def milk(self, cow, litres, *days_ago, session=MilkSession.MORNING):
        for ago in days_ago:
            db.session.add(MilkLog(tenant_id=cow.tenant_id, cow_id=cow.id, amount_liters=litres, session=session,
                                   recorded_by=self.owner.id, timestamp=farm_timestamp_for(self.day(-ago))))
        db.session.flush()

    def drying(self, cow):
        response = self.client.get(f'/api/animals/{cow.id}', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()['drying']

    def patch(self, cow, **body):
        return self.client.patch(f'/api/animals/{cow.id}', headers=self.headers, json=body)

    def settings(self, **body):
        return self.client.patch('/api/farm/settings', headers=self.headers, json=body)

    def dry_off(self, cow, headers=None, **body):
        return self.client.post(f'/api/animals/{cow.id}/dry-off', headers=headers or self.headers,
                                json={'reason': 'planned', **body})

    def still_milking(self, cow, headers=None):
        return self.client.post(f'/api/animals/{cow.id}/still-milking', headers=headers or self.headers)

    def board(self, query='', headers=None):
        response = self.client.get(f'/api/herd/drying{query}', headers=headers or self.headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def in_state(self, state):
        return [item['tag_number'] for item in self.board(f'?state={state}')['items']]
