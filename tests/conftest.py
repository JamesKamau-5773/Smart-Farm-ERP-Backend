from datetime import date, time

import pytest

from app import create_app, db
from app.models.livestock import HerdsmanRoutineTemplate
from app.models.supply import InventoryItem, InventoryTransaction, MilkLog
from config import TestConfig
from tests import database
from tests.factories import make_farm, make_tenant, make_user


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
        log = MilkLog(
            tenant_id=tenant.id,
            cow_id=cow_id,
            amount_liters=amount_liters,
            session=session_name,
            recorded_by=recorded_by,
        )
        if day is not None:
            log.timestamp = day
        db.session.add(log)
        db.session.flush()
        return log

    return _create
