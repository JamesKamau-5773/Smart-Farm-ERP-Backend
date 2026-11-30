from datetime import date, time

import pytest

from app import create_app, db
from app.models.livestock import HerdsmanRoutineTemplate
from app.models.supply import InventoryItem, InventoryTransaction
from config import TestConfig
from tests import database
from tests.factories import login_headers, make_farm, make_milk_log, make_tenant, make_user


@pytest.fixture
def app():
    app = create_app(TestConfig)
    with app.app_context():
        database.start_test()
        try:
            yield app
        finally:
            database.finish_test()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def tenant_factory(app):
    return make_tenant


@pytest.fixture
def farm_factory(app):
    return make_farm


@pytest.fixture
def user_factory(app):
    return make_user


@pytest.fixture
def routine_factory(app):
    def _create(*, tenant, task_title='Morning milking', display_order=1, is_active=True):
        routine = HerdsmanRoutineTemplate(
            tenant_id=tenant.id,
            start_time=time(6, 0),
            end_time=time(8, 0),
            task_title=task_title,
            task_description=f'{task_title} description',
            display_order=display_order,
            is_active=is_active,
        )
        db.session.add(routine)
        db.session.flush()
        return routine

    return _create


@pytest.fixture
def inventory_item_factory(app):
    def _create(*, tenant, name='Cotton Seed Cake', quantity=0, unit_cost=0, minimum_threshold=10):
        item = InventoryItem(
            tenant_id=tenant.id,
            name=name,
            category='Feed',
            unit='kg',
            current_qty=quantity,
            minimum_threshold=minimum_threshold,
            energy_mj_per_kg=0,
            protein_grams_per_kg=0,
            fiber_grams_per_kg=0,
            cost_per_kg=unit_cost,
        )
        db.session.add(item)
        db.session.flush()
        return item

    return _create


@pytest.fixture
def inventory_transaction_factory(app):
    def _create(*, item, transaction_type='OUT', quantity=1, unit_cost=0, logged_by=None):
        txn = InventoryTransaction(
            item_id=item.id,
            transaction_type=transaction_type,
            quantity=quantity,
            unit_cost=unit_cost,
            logged_by=logged_by,
        )
        db.session.add(txn)
        db.session.flush()
        return txn

    return _create


@pytest.fixture
def milk_log_factory(app):
    def _create(*, tenant, cow_id, amount_liters=0, session_name='Morning', recorded_by=None, day=None):
        return make_milk_log(tenant=tenant, cow_id=cow_id, amount_liters=amount_liters,
                             session_name=session_name, recorded_by=recorded_by, timestamp=day)

    return _create


@pytest.fixture
def default_tenant(app):
    """The first tenant (id 1, ids restart per test) with its farm, committed."""
    tenant = make_tenant(name='Default Tenant')
    make_farm(tenant=tenant, name='Default Farm')
    db.session.commit()
    return tenant


@pytest.fixture
def app_context(app, default_tenant):
    """An app context with the default tenant (id 1) in place; for service and repository tests."""
    return app


@pytest.fixture
def auth_token(app, default_tenant):
    """Access token of a farm owner (FARMER) in the default tenant.

    Signs in through a separate client, so the test's ``client`` holds no session cookie and a
    request without the token really is unauthenticated.
    """
    make_user(tenant=default_tenant, username='owner', role='FARMER')
    db.session.commit()
    return login_headers(app.test_client(), username='owner')['Authorization'].removeprefix('Bearer ')
