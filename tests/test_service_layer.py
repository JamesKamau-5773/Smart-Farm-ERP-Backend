"""Ratchet: services return data or raise ApiError; routes build HTTP responses.

A service that calls jsonify / error_response / make_response is coupled to Flask and can't be reused
(by a job, the CLI or another service). The modules below still do; convert them a few at a time and
remove each from the list. The list may only shrink.
"""
import ast
import pathlib
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
RESPONSE_BUILDERS = {'jsonify', 'error_response', 'make_response'}

NOT_YET_CONVERTED = {
    'account_invitation_service.py',
    'account_provisioning_service.py',
    'auth_service.py',
    'breeding_accounting_service.py',
    'cooperative_service.py',
    'demo_session_service.py',
    'medical_service.py',
    'mpesa_service.py',
    'nutrition_service.py',
    'page_access.py',
    'password_reset_service.py',
    'production_service.py',
    'vet_visit_service.py',
}


def _builds_responses(path: pathlib.Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call):
            name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
            if name in RESPONSE_BUILDERS:
                return True
    return False


class ServiceLayerRatchetTestCase(unittest.TestCase):

    def test_services_do_not_build_http_responses(self):
        offenders = {path.name for path in sorted((REPO_ROOT / 'app/services').rglob('*.py')) if _builds_responses(path)}
        self.assertEqual(offenders - NOT_YET_CONVERTED, set(),
                         'Return data or raise ApiError from services; build the response in the route.')

    def test_the_allowlist_only_shrinks(self):
        services = {path.name: path for path in (REPO_ROOT / 'app/services').rglob('*.py')}
        converted = {name for name in NOT_YET_CONVERTED if name in services and not _builds_responses(services[name])}
        missing = {name for name in NOT_YET_CONVERTED if name not in services}
        self.assertEqual(converted | missing, set(), 'Remove converted or deleted modules from NOT_YET_CONVERTED.')
        self.assertLessEqual(len(NOT_YET_CONVERTED), 13)
