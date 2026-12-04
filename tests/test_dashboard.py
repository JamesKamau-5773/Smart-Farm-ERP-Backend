import json
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from app import db
from app.models.finance import SalesLedger
from app.models.supply import MilkLog
from app.models.user import Role
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import (
    login_headers, make_buyer, make_cow, make_customer, make_delivery, make_farm, make_milk_log, make_tenant,
)


class DashboardAPITestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.auth_headers = self.get_auth_headers()
        self.cow = self.create_cow()

    def _setup_dashboard_data(self):
        """A consistent set of data for dashboard tests, all on the farm's current day."""
        today = farm_today()
        now = datetime.now(timezone.utc)
        buyer = make_buyer(tenant=self.tenant)
        customer = make_customer(tenant=self.tenant)

        # Production: 50L total, 45L saleable
        for liters, saleable in ((25, True), (20, True), (5, False)):
            make_milk_log(tenant=self.tenant, cow_id=self.cow.id, amount_liters=liters,
                          recorded_by=self.auth_user.id, is_saleable=saleable, timestamp=now)

        # Sales: 10L to buyer, 15.5L to customer = 25.5L total sold
        db.session.add(SalesLedger(
            tenant_id=self.tenant.id,
            buyer_id=buyer.id,
            date=today,
            liters_sold=10,
            price_per_liter=50,
            total_amount=500
        ))
        make_delivery(tenant=self.tenant, customer=customer, day=today, liters=15.5, price_per_liter=60)
        db.session.commit()

    @patch('app.api.dashboard.FinanceService.get_daily_financial_summary')
    def test_get_production_summary_uses_finance_service_and_calculates_metrics(self, mock_get_summary):
        """
        Test that GET /api/production/summary correctly uses FinanceService for financial data
        and calculates its own operational metrics.
        """
        # 1. Mock the FinanceService to provide controlled financial data
        # Decimals, as the real FinanceService returns.
        mock_get_summary.return_value = {
            'revenue_total_kes': Decimal('1234.56'),
            'feed_cost_total_kes': Decimal('500.00'),
            'net_margin_kes': Decimal('734.56'),
            'other_expenses_kes': Decimal('0'),
            'total_costs_kes': Decimal('500.00'),
        }

        # 2. Setup the operational data (milk logs, sales, etc.)
        self._setup_dashboard_data()

        # 3. Make API call
        response = self.client.get('/api/production/summary', headers=self.auth_headers)

        # 4. Assertions
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode())

        # Assert that financial data comes directly from the mocked service
        self.assertAlmostEqual(data['revenue_total_kes'], 1234.56)
        self.assertAlmostEqual(data['feed_cost_total_kes'], 500.0)
        self.assertAlmostEqual(data['net_margin_kes'], 734.56)

        # Assert that operational data is still calculated correctly by the endpoint itself
        self.assertIn('total_sold_liters', data)
        self.assertIn('remaining_milk_liters', data)
        self.assertAlmostEqual(data['production_total_liters'], 50.0)

        expected_saleable = 45.0
        expected_sold = 10.0 + 15.5  # 25.5
        expected_remaining = expected_saleable - expected_sold  # 19.5

        self.assertAlmostEqual(data['saleable_liters'], expected_saleable)
        self.assertAlmostEqual(data['total_sold_liters'], expected_sold)
        self.assertAlmostEqual(data['remaining_milk_liters'], expected_remaining)
        mock_get_summary.assert_called_once()

    def test_get_dashboard_alias_returns_production_summary(self):
        """
        Test that the alias GET /api/dashboard successfully returns the same data
        as /api/production/summary.
        """
        self._setup_dashboard_data()

        # Call the alias endpoint
        response = self.client.get('/api/dashboard', headers=self.auth_headers)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode())

        # Assert a few key values to confirm it's the right data
        self.assertIn('production_total_liters', data)
        self.assertAlmostEqual(data['production_total_liters'], 50.0)
        self.assertAlmostEqual(data['total_sold_liters'], 25.5)
        self.assertAlmostEqual(data['remaining_milk_liters'], 19.5)

class DashboardAlertCountTenantScopeTestCase(BaseTestCase):
    """operational_alerts is today's flagged milk records of the signed-in farm only."""

    def setUp(self):
        super().setUp()
        self.headers_a = self.get_auth_headers()
        self.tenant_b = make_tenant(name='Second Farm')
        make_farm(tenant=self.tenant_b, name='Second Farm')
        db.session.commit()
        self.create_user(username='owner_b', password='password', role=Role.FARMER, tenant=self.tenant_b)
        self.headers_b = login_headers(self.client, username='owner_b', password='password')

        now = datetime.now(timezone.utc)
        self._logs(self.tenant, 'A', [MilkLog.STATUS_FLAGGED, MilkLog.STATUS_FLAGGED, MilkLog.STATUS_VERIFIED], now)
        self._logs(self.tenant_b, 'B', [MilkLog.STATUS_FLAGGED], now)
        db.session.commit()

    def _logs(self, tenant, prefix, statuses, timestamp):
        for index, status in enumerate(statuses):
            cow = make_cow(tenant=tenant, tag_number=f'{prefix}-{index}', status='Lactating')
            make_milk_log(tenant=tenant, cow_id=cow.id, amount_liters=10, status=status, timestamp=timestamp)

    def _alerts(self, path, headers):
        response = self.client.get(path, headers=headers)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()['operational_alerts']

    def test_each_farm_sees_only_its_own_flagged_records(self):
        self.assertEqual(self._alerts('/api/dashboard', self.headers_a), 2)
        self.assertEqual(self._alerts('/api/dashboard', self.headers_b), 1)

    def test_dashboard_matches_production_summary(self):
        for headers in (self.headers_a, self.headers_b):
            self.assertEqual(self._alerts('/api/dashboard', headers),
                             self._alerts('/api/production/summary', headers))
