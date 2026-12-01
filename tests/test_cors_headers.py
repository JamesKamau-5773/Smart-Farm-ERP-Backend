"""Cross-origin responses let the frontend read Retry-After and X-Request-ID, and nothing else extra."""
from app import limiter
from tests.base import BaseTestCase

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
        self.assertEqual(self._exposed(response), {'retry-after', 'x-request-id'})
        self.assertTrue(response.headers.get('X-Request-ID'))

    def test_other_origins_get_no_cors_headers(self):
        response = self.client.get('/health', headers={'Origin': 'https://evil.example'})
        self.assertIsNone(response.headers.get('Access-Control-Allow-Origin'))
        self.assertIsNone(response.headers.get('Access-Control-Expose-Headers'))
