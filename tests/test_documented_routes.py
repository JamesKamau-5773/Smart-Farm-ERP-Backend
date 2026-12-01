"""README.md and backend-endpoint-map.md list only routes the app actually serves."""
import pathlib
import re
import unittest

from app import create_app
from config import TestConfig

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCUMENTS = ('README.md', 'backend-endpoint-map.md')
# `METHOD /path` in backticks, e.g. `GET /api/finance/ledger` or `GET|POST /api/production/yield`.
ROUTE = re.compile(r'`((?:GET|POST|PUT|PATCH|DELETE)(?:\|(?:GET|POST|PUT|PATCH|DELETE))*) (/[^`\s?]*)')
# Path parameters are written <id>, <int:id>, {id} or :id in the docs.
PARAM = re.compile(r'<[^>]+>|\{[^}]+\}|:[a-z_]+')


def _normalise(path: str) -> str:
    return PARAM.sub('<p>', path.rstrip('/') or '/')


def documented_routes():
    for name in DOCUMENTS:
        text = (REPO_ROOT / name).read_text()
        for match in ROUTE.finditer(text):
            for method in match.group(1).split('|'):
                yield name, method, match.group(2)


class DocumentedRoutesTestCase(unittest.TestCase):

    def test_every_documented_route_is_registered(self):
        app = create_app(TestConfig)
        served = {
            (method, _normalise(rule.rule))
            for rule in app.url_map.iter_rules()
            for method in rule.methods - {'HEAD', 'OPTIONS'}
        }
        missing = sorted(
            f'{doc}: {method} {path}'
            for doc, method, path in documented_routes()
            if (method, _normalise(path)) not in served
        )
        self.assertEqual(missing, [], 'Documented but not registered; fix the docs (or the code)')

    def test_the_check_reads_the_documents(self):
        self.assertGreater(len(list(documented_routes())), 50)
