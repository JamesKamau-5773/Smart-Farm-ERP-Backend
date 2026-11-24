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


def make_cow(*, tenant: Tenant, tag_number: str = 'COW-001', name: Optional[str] = None,
             status: Optional[str] = None, date_of_birth=None, **fields):
    """A cow with every required column filled; ``status`` is the stored lifecycle status."""
    from datetime import date

    from app.models.livestock import Cow

    cow = Cow(
        tenant_id=tenant.id,
        tag_number=tag_number,
        name=name or tag_number,
        date_of_birth=date_of_birth or date(2020, 1, 1),
        **({'status': status} if status else {}),
        **fields,
    )
    db.session.add(cow)
    db.session.flush()
    return cow


def make_customer(*, tenant: Tenant, name: str = 'Mama Njeri', phone_number: str = '0712000100', **fields):
    from app.models.finance import Customer

    customer = Customer(tenant_id=tenant.id, name=name, phone_number=phone_number, **fields)
    db.session.add(customer)
    db.session.flush()
    return customer


def make_buyer(*, tenant: Tenant, name: str = 'Brookside Collection', agreed_rate_per_liter=50, **fields):
    from app.models.finance import Buyer

    buyer = Buyer(tenant_id=tenant.id, name=name, agreed_rate_per_liter=agreed_rate_per_liter, **fields)
    db.session.add(buyer)
    db.session.flush()
    return buyer


def make_delivery(*, tenant: Tenant, customer, day=None, liters=10, price_per_liter=50, **fields):
    from datetime import date
    from decimal import Decimal

    from app.models.finance import Delivery

    liters, price = Decimal(str(liters)), Decimal(str(price_per_liter))
    delivery = Delivery(
        tenant_id=tenant.id, customer_id=customer.id, date=day or date(2026, 1, 1),
        liters_delivered=liters, billable_liters=liters, price_per_liter=price,
        total_price=liters * price, **fields,
    )
    db.session.add(delivery)
    db.session.flush()
    return delivery


def make_milk_log(*, tenant: Tenant, cow_id: int, amount_liters=0, session_name: str = 'Morning',
                  recorded_by: Optional[int] = None, timestamp=None, **fields):
    """A milk log with every required column filled. ``recorded_by`` defaults to the tenant's
    first user, created if the tenant has none."""
    from app.models.supply import MilkLog

    if recorded_by is None:
        recorder = User.query.filter_by(tenant_id=tenant.id).order_by(User.id).first() \
            or make_user(tenant=tenant, username=f'recorder_{tenant.id}')
        recorded_by = recorder.id
    log = MilkLog(
        tenant_id=tenant.id, cow_id=cow_id, amount_liters=amount_liters, session=session_name,
        recorded_by=recorded_by, **fields,
    )
    if timestamp is not None:
        log.timestamp = timestamp
    db.session.add(log)
    db.session.flush()
    return log
