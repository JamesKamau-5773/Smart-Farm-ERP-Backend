import json
from tests.base import BaseTestCase
from flask import Blueprint, abort

from app.utils.api_errors import ErrorCode, error_response

# Create a temporary blueprint to test error handlers
errors_test_bp = Blueprint('errors_test', __name__)

@errors_test_bp.route('/test-400')
def route_400():
    return error_response(ErrorCode.VALIDATION_ERROR, "Bad request. Please check your payload.", status=400)


@errors_test_bp.route('/test-abort-400')
def route_abort_400():
    abort(400)

@errors_test_bp.route('/test-500')
def route_500():
    raise RuntimeError('unhandled')

class ErrorHandlerTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.app.register_blueprint(errors_test_bp)
        # Ensure Flask does not re-raise exceptions so our global handlers run
        self.app.testing = False

    def test_404_not_found(self):
        """Test the global 404 error handler."""
        with self.client:
            response = self.client.get('/a-route-that-does-not-exist')
            self.assertEqual(response.status_code, 404)
            data = json.loads(response.data.decode())
            self.assertEqual(data['error'], 'Resource not found.')
            self.assertEqual(data['code'], ErrorCode.NOT_FOUND)

    def test_400_bad_request(self):
        """Test the global 400 error handler."""
        with self.client:
            response = self.client.get('/test-400')
            self.assertEqual(response.status_code, 400)
            data = json.loads(response.data.decode())
            self.assertEqual(data['error'], 'Bad request. Please check your payload.')
            self.assertEqual(data['code'], ErrorCode.VALIDATION_ERROR)

    def test_405_method_not_allowed(self):
        """Test the global 405 error handler."""
        with self.client:
            response = self.client.post('/health') # /health is a GET route
            self.assertEqual(response.status_code, 405)
            data = json.loads(response.data.decode())
            self.assertEqual(data['error'], 'Method not allowed for this endpoint.')
            self.assertEqual(data['code'], ErrorCode.METHOD_NOT_ALLOWED)

    def test_500_internal_server_error(self):
        """Test the global 500 error handler for unhandled exceptions."""
        with self.client:
            response = self.client.get('/test-500')
            self.assertEqual(response.status_code, 500)
            data = json.loads(response.data.decode())
            self.assertIn('An unexpected internal server error occurred.', data['error'])
            self.assertEqual(data['code'], ErrorCode.INTERNAL_ERROR)

    def test_framework_http_errors_use_the_envelope(self):
        """abort(400) used to answer {"code": 400, "name", "description"} with no `error`."""
        response = self.client.get('/test-abort-400')
        self.assertEqual(response.status_code, 400)
        data = response.get_json()
        self.assertEqual(data['code'], ErrorCode.VALIDATION_ERROR)
        self.assertIsInstance(data['error'], str)
        self.assertNotIn('name', data)
