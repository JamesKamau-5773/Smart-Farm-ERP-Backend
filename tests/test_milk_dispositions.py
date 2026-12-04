import json
from datetime import date, timedelta
from decimal import Decimal

from app import db
from app.models.livestock import Cow, CowStatus
from app.models.supply import MilkDisposition, MilkDispositionType, MilkLog
from app.models.user import Role
from app.repositories.milk_disposition_repo import MilkDispositionRepository
from app.utils.clock import farm_today, utc_now
from tests.base import BaseTestCase
from tests.factories import make_tenant, make_user


class MilkDispositionTestCase(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.farmer = self.create_user(username='farmer', password='password', role=Role.FARMER)
        self.producer = Cow(tenant_id=self.tenant.id,
            tag_number='MILKER-001',
            date_of_birth=date(2022, 1, 1),
            status=CowStatus.LACTATING,
        )
        self.calf = Cow(tenant_id=self.tenant.id,
            tag_number='CALF-001',
            name='Young One',
            date_of_birth=farm_today(),
            status=CowStatus.CALF,
        )
        db.session.add_all([self.producer, self.calf])
        db.session.flush()
        db.session.add(MilkLog(
            tenant_id=self.farmer.tenant_id,
            cow_id=self.producer.id,
            amount_liters=Decimal('10.00'),
            session='Morning',
            timestamp=utc_now(),
            recorded_by=self.farmer.id,
            is_saleable=True,
            anomaly_flag=False,
        ))
        db.session.commit()
        self.client.post(
            '/api/auth/login',
            data=json.dumps({'username': 'farmer', 'password': 'password'}),
            content_type='application/json',
        )

    def test_record_and_list_calf_feeding(self):
        response = self.client.post(
            '/api/production/milk-dispositions',
            data=json.dumps({
                'type': 'CALF_FEED',
                'calf_id': self.calf.id,
                'liters': 3,
                'date': farm_today().isoformat(),
                'notes': 'Morning bottle',
            }),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 201)
        payload = json.loads(response.data.decode())['disposition']
        self.assertEqual(payload['type'], 'CALF_FEED')
        self.assertEqual(payload['liters'], 3.0)
        self.assertEqual(payload['calf']['tag_number'], 'CALF-001')
        self.assertEqual(MilkDisposition.query.count(), 1)

        list_response = self.client.get(
            f'/api/production/milk-dispositions?date={farm_today().isoformat()}'
        )
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(json.loads(list_response.data.decode())['count'], 1)
        self.assertEqual(json.loads(list_response.data.decode())['total_liters'], 3.0)

        dashboard_response = self.client.get('/api/dashboard')
        self.assertEqual(dashboard_response.status_code, 200)
        dashboard = json.loads(dashboard_response.data.decode())
        self.assertEqual(dashboard['calf_fed_liters'], 3.0)
        self.assertEqual(dashboard['remaining_milk_liters'], 7.0)

    def test_calf_feeding_cannot_exceed_available_milk(self):
        response = self.client.post(
            '/api/production/milk-dispositions',
            data=json.dumps({'calf_id': self.calf.id, 'liters': 11}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn('Available: 10.00 liters', json.loads(response.data.decode())['error'])
        self.assertEqual(MilkDisposition.query.count(), 0)

    def test_calf_feeding_rejects_non_calf_animal(self):
        response = self.client.post(
            '/api/production/milk-dispositions',
            data=json.dumps({'calf_id': self.producer.id, 'liters': 1}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.data.decode())['error'], 'Selected animal must have Calf status.')

    def test_calf_feeding_rejects_unsupported_disposition_type(self):
        response = self.client.post(
            '/api/production/milk-dispositions',
            data=json.dumps({'type': 'SOLD', 'calf_id': self.calf.id, 'liters': 1}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.data.decode())['error'], 'type must be CALF_FEED.')

    # BR-049: limit (newest first) and a date range; count and total_liters cover every match.
    def _feedings(self, *dated_liters):
        today = farm_today()
        created = [MilkDispositionRepository.create(
            tenant_id=self.tenant.id, disposition_type=MilkDispositionType.CALF_FEED,
            disposition_date=today - timedelta(days=days_ago), liters=Decimal(str(liters)), calf_id=self.calf.id,
            notes=None, recorded_by=self.farmer.id) for days_ago, liters in dated_liters]
        db.session.commit()
        return [(feeding.id, feeding.disposition_date.isoformat()) for feeding in created]

    def _list(self, **args):
        response = self.client.get('/api/production/milk-dispositions', query_string=args)
        return response.status_code, response.get_json()

    def test_limit_sends_the_newest_and_totals_cover_every_feeding(self):
        feedings = self._feedings((3, 1.5), (0, 2.3), (1, 1), (0, 0.5), (2, 4))
        status, body = self._list(limit=2)
        self.assertEqual(status, 200)
        # Newest day first, then the later-recorded feeding of that day.
        self.assertEqual([item['id'] for item in body['items']], [feedings[3][0], feedings[1][0]])
        self.assertEqual((body['count'], body['total_liters']), (5, 9.3))

    def test_date_range_is_inclusive_and_totals_follow_it(self):
        self._feedings((5, 1), (3, 2), (2, 3), (1, 4), (0, 5))
        today = farm_today()
        status, body = self._list(date_from=(today - timedelta(days=3)).isoformat(),
                                  date_to=(today - timedelta(days=1)).isoformat(), limit=1)
        self.assertEqual(status, 200)
        self.assertEqual([item['liters'] for item in body['items']], [4.0])
        self.assertEqual((body['count'], body['total_liters']), (3, 9.0))

    def test_without_the_new_parameters_the_list_is_unchanged(self):
        self._feedings((1, 1), (0, 2))
        status, body = self._list()
        self.assertEqual((status, len(body['items']), body['count'], body['total_liters']), (200, 2, 2, 3.0))

    def test_feedings_of_another_farm_are_never_counted(self):
        other = make_tenant(name='Other farm')
        other_calf = Cow(tenant_id=other.id, tag_number='CALF-X', date_of_birth=farm_today(), status=CowStatus.CALF)
        db.session.add(other_calf)
        db.session.flush()
        MilkDispositionRepository.create(tenant_id=other.id, disposition_type=MilkDispositionType.CALF_FEED,
                                         disposition_date=farm_today(),
                                         liters=Decimal('7'), calf_id=other_calf.id, notes=None,
                                         recorded_by=make_user(tenant=other, username='other_farmer').id)
        self._feedings((0, 1))
        status, body = self._list(limit=5)
        self.assertEqual((len(body['items']), body['count'], body['total_liters']), (1, 1, 1.0))

    def test_bad_limit_or_range_is_refused(self):
        for args in ({'limit': 0}, {'limit': 'five'}, {'limit': 201}, {'date_from': '04-12-2026'},
                     {'date_from': '2026-12-04', 'date_to': '2026-12-01'}):
            status, body = self._list(**args)
            self.assertEqual((status, body['code']), (400, 'VALIDATION_ERROR'), args)
