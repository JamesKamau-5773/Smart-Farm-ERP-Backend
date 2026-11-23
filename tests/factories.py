"""Builders for test records, shared by BaseTestCase (tests/base.py) and the pytest fixtures
(tests/conftest.py). Each adds the record and flushes; the caller decides when to commit.
"""
from __future__ import annotations

from typing import Optional

from app import db
from app.models.farm import Farm
from app.models.tenant import Tenant
from app.models.user import Role, User

DEFAULT_PASSWORD = 'password'


def make_tenant(*, name: str = 'Tenant', tenant_type: str = 'single') -> Tenant:
    tenant = Tenant(name=name, tenant_type=tenant_type)
    db.session.add(tenant)
    db.session.flush()
    return tenant


def make_farm(*, tenant: Tenant, name: str = 'Farm') -> Farm:
    farm = Farm(tenant_id=tenant.id, name=name)
    db.session.add(farm)
    db.session.flush()
    return farm


def make_user(*, tenant: Tenant, username: str, password: str = DEFAULT_PASSWORD, role: str = Role.FARMER,
              name: Optional[str] = None, email: Optional[str] = None,
              identifier: Optional[str] = None) -> User:
    user = User(
        tenant_id=tenant.id,
        identifier=identifier or f'{username}_id',
        username=username,
        name=name or username,
        email=email or f'{username}@example.com',
        role=role,
    )
    user.set_password(password)
    db.session.add(user)
    db.session.flush()
    return user


def bearer(token: str) -> dict:
    return {'Authorization': f'Bearer {token}'}


def login_headers(client, *, username: str, password: str = DEFAULT_PASSWORD) -> dict:
    """Signs in through the API and returns Authorization headers for that session."""
    response = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert response.status_code == 200, response.get_json()
    return bearer(response.get_json()['access_token'])
