"""The farm's short code (MS-0012): assigned on insert, unique, in the session subscription."""
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.tenant import Tenant, format_farm_code
from app.utils.clock import farm_today
from tests.base import BaseTestCase
from tests.factories import make_tenant

_MIGRATION = Path(__file__).resolve().parents[1] / 'migrations' / 'versions' / 'w5b6c7d8e9f0_tenant_farm_code.py'


def _migration():
    spec = importlib.util.spec_from_file_location('farm_code_migration', _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('number, code', [(1, 'MS-0001'), (12, 'MS-0012'), (9999, 'MS-9999'), (12345, 'MS-12345')])
def test_format(number, code):
    assert format_farm_code(number) == code


def test_every_new_tenant_gets_the_next_code(app):
    first, second = make_tenant(name='A'), make_tenant(name='B')
    assert (first.farm_code, second.farm_code) == ('MS-0001', 'MS-0002')
    # Fits the M-Pesa account reference (at most 12 characters).
    assert len(first.farm_code) <= 12


def test_codes_are_unique(app):
    first = make_tenant(name='A')
    db.session.commit()
    db.session.add(Tenant(name='B', farm_code=first.farm_code))
    with pytest.raises(IntegrityError):
        db.session.flush()
    db.session.rollback()


@pytest.mark.parametrize('number', [1, 12, 9999, 12345])
def test_the_migration_backfill_formats_codes_like_the_model(app, number):
    sql = text(f'SELECT {_migration().CODE_SQL} FROM (SELECT CAST(:n AS bigint) AS n) AS rows')
    assert db.session.execute(sql, {'n': number}).scalar() == format_farm_code(number)


class FarmCodeInSessionTestCase(BaseTestCase):

    def test_the_subscription_object_carries_the_farm_code(self):
        self.create_user(username='owner', password='password', role='FARMER')
        self.app.config['SUBSCRIPTION_LAUNCH_DATE'] = farm_today()
        client = self.app.test_client(use_cookies=False)
        login = client.post('/api/auth/login', json={'username': 'owner', 'password': 'password'}).get_json()
        self.assertEqual(login['subscription']['farm_code'], self.tenant.farm_code)
        self.assertRegex(self.tenant.farm_code, r'^MS-\d{4,}$')
