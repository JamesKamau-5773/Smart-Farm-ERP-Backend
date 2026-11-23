"""Test database lifecycle: the schema is built once per test process; every test starts empty.

Building 68 tables for every test made the suite take ~40 minutes. Instead:

* the first test in a process drops and recreates the schema (``db.create_all``);
* every test, before it runs, deletes the rows of the tables that have any and restarts
  every id sequence (the effect of ``TRUNCATE ... RESTART IDENTITY`` on all tables, without
  TRUNCATE's cost of replacing every table's storage).

Emptying tables, not savepoint rollback, because almost every code path under test commits
(``db.session.commit()``), and some tests need committed data visible to another
connection (advisory locks, raw SQL). Restarting the sequences means a test sees exactly
the ids it saw with a freshly built schema.

Both BaseTestCase (tests/base.py) and the pytest ``app`` fixture (tests/conftest.py) use
this module; nothing else in the suite creates or drops tables.
"""
from __future__ import annotations

import importlib
import pkgutil

from sqlalchemy import text

from app import db

_schema_ready = False


def _import_all_models() -> None:
    """Registers every model's table before the schema is built, whichever test runs first."""
    import app.models as models_package

    for module in pkgutil.iter_modules(models_package.__path__):
        importlib.import_module(f'{models_package.__name__}.{module.name}')


_reset_sql = None


def _build_reset_sql(connection):
    """One query naming the tables that hold rows, and one statement resetting every sequence."""
    tables = [table.name for table in db.metadata.sorted_tables]
    probe = ' UNION ALL '.join(
        f"SELECT '{name}' AS name WHERE EXISTS (SELECT 1 FROM \"{name}\")" for name in tables
    )
    sequences = connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind = 'S' AND n.nspname = current_schema()"
    )).scalars().all()
    restart = 'SELECT ' + ', '.join(f"setval('\"{name}\"', 1, false)" for name in sequences) if sequences else None
    return probe, restart


def _empty_all_tables() -> None:
    """Deletes every row (only tables that have any, children first) and restarts every id sequence.

    Equivalent to ``TRUNCATE ... RESTART IDENTITY`` on all tables, but TRUNCATE replaces the
    storage of every table and index on every test, which was most of the suite's run time.
    """
    global _reset_sql
    with db.engine.begin() as connection:
        if _reset_sql is None:
            _reset_sql = _build_reset_sql(connection)
        probe, restart = _reset_sql
        filled = set(connection.execute(text(probe)).scalars().all())
        for table in reversed(db.metadata.sorted_tables):
            if table.name in filled:
                connection.execute(table.delete())
        if restart:
            connection.execute(text(restart))


def start_test() -> None:
    """Call inside the test's app context, before any data is written."""
    global _schema_ready
    db.session.rollback()
    db.session.remove()
    if not _schema_ready:
        _import_all_models()
        db.drop_all()
        db.create_all()
        _schema_ready = True
    else:
        _empty_all_tables()


def finish_test() -> None:
    """Call inside the test's app context when it ends, even if it failed."""
    db.session.rollback()
    db.session.remove()
    db.engine.dispose()
