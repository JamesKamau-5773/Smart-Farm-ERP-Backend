from tests.base import BaseTestCase


class FinanceAPITestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.auth_headers = self.get_auth_headers()

    def test_unit_cost_endpoint_was_retired(self):
        """GET /api/unit-cost (feed cost per litre) was removed in bca1970 (2026-08-17) and the
        frontend does not call it; cost per litre is in GET /api/reports/dairy-unit-economics,
        covered in tests/test_reports.py."""
        response = self.client.get('/api/unit-cost', headers=self.auth_headers)
        self.assertEqual(response.status_code, 404)
