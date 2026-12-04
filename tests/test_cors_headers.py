"""Cross-origin responses let the frontend read Retry-After, X-Request-ID and a download's
Content-Disposition (its filename), and nothing else extra."""
from app import limiter
from app.models.user import Role
from tests.base import BaseTestCase
from tests.factories import make_customer

FRONTEND = 'http://localhost:5173'


class ExposedHeadersTestCase(BaseTestCase):

    def _exposed(self, response):
        return {h.strip().lower() for h in response.headers.get('Access-Control-Expose-Headers', '').split(',') if h.strip()}

    def test_a_429_exposes_retry_after(self):
        @self.app.route('/api/cors-limited')
        @limiter.limit('1 per minute')
        def cors_limited():
            return {'ok': True}

        headers = {'Origin': FRONTEND}
        self.assertEqual(self.client.get('/api/cors-limited', headers=headers).status_code, 200)
        limited = self.client.get('/api/cors-limited', headers=headers)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.get_json()['code'], 'RATE_LIMITED')
        self.assertTrue(limited.headers.get('Retry-After'))
        self.assertEqual(limited.headers.get('Access-Control-Allow-Origin'), FRONTEND)
        self.assertIn('retry-after', self._exposed(limited))

    def test_every_response_exposes_the_request_id_and_not_the_rate_limit_counters(self):
        response = self.client.get('/health', headers={'Origin': FRONTEND})
        self.assertEqual(self._exposed(response), {'retry-after', 'x-request-id', 'content-disposition'})
        self.assertTrue(response.headers.get('X-Request-ID'))

    def test_a_report_download_exposes_its_filename(self):
        customer = make_customer(tenant=self.tenant, name='Mama Njeri')
        headers = {**self.get_auth_headers(Role.FARMER), 'Origin': FRONTEND}
        response = self.client.get('/api/reports/buyer-statement', headers=headers, query_string={
            'buyer_id': customer.id, 'start_date': '2026-04-01', 'end_date': '2026-04-30', 'format': 'pdf'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get('Access-Control-Allow-Origin'), FRONTEND)
        self.assertIn('attachment', response.headers.get('Content-Disposition', ''))
        self.assertIn('content-disposition', self._exposed(response))

    def test_other_origins_get_no_cors_headers(self):
        response = self.client.get('/health', headers={'Origin': 'https://evil.example'})
        self.assertIsNone(response.headers.get('Access-Control-Allow-Origin'))
        self.assertIsNone(response.headers.get('Access-Control-Expose-Headers'))
