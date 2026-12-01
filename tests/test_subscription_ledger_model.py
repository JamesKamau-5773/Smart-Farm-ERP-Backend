"""The subscription ledger is append-only, with one trial grant per farm."""
import pytest
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from tests.factories import make_tenant


def _entry(tenant, **kwargs):
    entry = SubscriptionLedgerEntry(tenant_id=tenant.id, **kwargs)
    db.session.add(entry)
    db.session.commit()
    return entry


def test_entries_cannot_be_edited_or_deleted(app):
    tenant = make_tenant(name='Farm')
    entry = _entry(tenant, kind=LedgerKind.COMP, days=10, reason='Pilot farm')

    entry.days = 90
    with pytest.raises(ValueError, match='append-only'):
        db.session.commit()
    db.session.rollback()

    db.session.delete(db.session.get(SubscriptionLedgerEntry, entry.id))
    with pytest.raises(ValueError, match='append-only'):
        db.session.commit()
    db.session.rollback()
    assert db.session.get(SubscriptionLedgerEntry, entry.id).days == 10


def test_one_trial_grant_per_farm(app):
    tenant = make_tenant(name='Farm')
    _entry(tenant, kind=LedgerKind.TRIAL_GRANT, days=30)
    with pytest.raises(IntegrityError):
        _entry(tenant, kind=LedgerKind.TRIAL_GRANT, days=30)
    db.session.rollback()


def test_an_entry_is_revoked_at_most_once(app):
    tenant = make_tenant(name='Farm')
    comp = _entry(tenant, kind=LedgerKind.COMP, days=10, reason='Pilot farm')
    _entry(tenant, kind=LedgerKind.REVOCATION, revokes_entry_id=comp.id, reason='Given by mistake')
    with pytest.raises(IntegrityError):
        _entry(tenant, kind=LedgerKind.REVOCATION, revokes_entry_id=comp.id, reason='Again')
    db.session.rollback()
