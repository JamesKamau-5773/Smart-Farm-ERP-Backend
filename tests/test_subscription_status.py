"""Subscription status from dates and the ledger, through the clock (time travel across farm
midnight, the launch switch, founding farms, grace, read-only and renewals)."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
import time_machine

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.tenant import Tenant
from app.services import subscription_prices as prices
from app.services import subscription_service as service
from app.services.subscription_status import Coverage, Status, build_timeline, status_on
from tests.factories import make_cow, make_tenant

EAT = ZoneInfo('Africa/Nairobi')
LAUNCH = date(2027, 1, 1)


def eat(year, month, day, hour=12, minute=0, second=0):
    return datetime(year, month, day, hour, minute, second, tzinfo=EAT)


@pytest.fixture
def launched(app):
    app.config['SUBSCRIPTION_LAUNCH_DATE'] = LAUNCH
    yield app
    app.config['SUBSCRIPTION_LAUNCH_DATE'] = None


def farm(created_at, **kwargs):
    tenant = make_tenant(name='Farm', **kwargs)
    tenant.created_at = created_at
    db.session.commit()
    return tenant


def add_entry(tenant, kind, at, **fields):
    entry = SubscriptionLedgerEntry(tenant_id=tenant.id, kind=kind, effective_at=at, recorded_at=at, **fields)
    db.session.add(entry)
    db.session.commit()
    return entry


def state_at(tenant, moment):
    with time_machine.travel(moment, tick=False):
        return service.compute_state(db.session.get(Tenant, tenant.id))


def fill_founding_slots(count, created_at):
    db.session.add_all([Tenant(name=f'Early {n}', created_at=created_at) for n in range(count)])
    db.session.commit()


# -- the pure timeline -------------------------------------------------------------------------

def test_trial_period_grace_and_read_only_days():
    timeline = build_timeline(trial_start=date(2027, 1, 1), trial_days=30, coverage=[])
    assert timeline.trial_last_day == date(2027, 1, 30)
    assert status_on(timeline, date(2027, 1, 1)) == (Status.TRIAL, 30)
    assert status_on(timeline, date(2027, 1, 30)) == (Status.TRIAL, 1)
    assert status_on(timeline, date(2027, 1, 31)) == (Status.GRACE, 3)
    assert status_on(timeline, date(2027, 2, 2)) == (Status.GRACE, 1)
    assert status_on(timeline, date(2027, 2, 3)) == (Status.READ_ONLY, 0)
    assert timeline.read_only_from == date(2027, 2, 3)


def test_paying_before_read_only_extends_from_the_period_end():
    for paid in (date(2027, 1, 10), date(2027, 2, 2)):  # in the trial, last grace day
        timeline = build_timeline(trial_start=date(2027, 1, 1), trial_days=30,
                                  coverage=[Coverage(day=paid, months=1, is_payment=True)])
        assert timeline.period_last_day == date(2027, 2, 28)
        assert timeline.first_paid_day == date(2027, 1, 31)


def test_paying_after_read_only_runs_from_the_payment_day():
    timeline = build_timeline(trial_start=date(2027, 1, 1), trial_days=30,
                              coverage=[Coverage(day=date(2027, 3, 10), months=2, is_payment=True)])
    assert timeline.period_last_day == date(2027, 5, 9)
    assert status_on(timeline, date(2027, 3, 10)) == (Status.ACTIVE, 61)


def test_no_trial_is_read_only_until_paid():
    timeline = build_timeline(trial_start=date(2027, 3, 1), trial_days=0, coverage=[])
    assert timeline.trial_last_day is None
    assert status_on(timeline, date(2027, 3, 1)) == (Status.READ_ONLY, 0)
    paid = build_timeline(trial_start=date(2027, 3, 1), trial_days=0,
                          coverage=[Coverage(day=date(2027, 3, 2), months=1, is_payment=True)])
    assert paid.period_last_day == date(2027, 4, 1)


def test_comps_stack():
    timeline = build_timeline(trial_start=date(2027, 1, 1), trial_days=30, coverage=[
        Coverage(day=date(2027, 1, 5), days=10), Coverage(day=date(2027, 1, 6), days=90)])
    assert timeline.period_last_day == date(2027, 1, 30) + timedelta(days=100)


# -- the launch switch -------------------------------------------------------------------------

def test_nothing_before_launch_or_without_a_launch_date(app):
    tenant = farm(eat(2026, 6, 1))
    assert state_at(tenant, eat(2027, 6, 1)) is None              # unset
    app.config['SUBSCRIPTION_LAUNCH_DATE'] = LAUNCH
    try:
        assert state_at(tenant, eat(2026, 12, 31, 23, 59, 59)) is None  # the day before, farm time
        assert state_at(tenant, eat(2027, 1, 1, 0, 0, 0)).status == Status.TRIAL
    finally:
        app.config['SUBSCRIPTION_LAUNCH_DATE'] = None


def test_launch_switch_follows_farm_midnight_not_utc(launched):
    tenant = farm(eat(2026, 6, 1))
    # 2026-12-31 21:30 UTC is already 2027-01-01 00:30 in Nairobi.
    assert state_at(tenant, datetime(2026, 12, 31, 21, 30, tzinfo=timezone.utc)) is not None
    assert state_at(tenant, datetime(2026, 12, 31, 20, 59, 59, tzinfo=timezone.utc)) is None


# -- trials and founding farms -----------------------------------------------------------------

def test_existing_founding_farm_gets_60_days_from_launch(launched):
    tenant = farm(eat(2026, 6, 1))
    state = state_at(tenant, eat(2027, 1, 1))
    assert state.is_founding
    assert state.timeline.trial_last_day == LAUNCH + timedelta(days=59)
    assert state_at(tenant, eat(2027, 3, 1, 23, 59, 59)).status == Status.TRIAL
    assert state_at(tenant, eat(2027, 3, 2, 0, 0, 0)).status == Status.GRACE
    assert state_at(tenant, eat(2027, 3, 4, 23, 59, 59)).status == Status.GRACE
    read_only = state_at(tenant, eat(2027, 3, 5, 0, 0, 0))
    assert read_only.status == Status.READ_ONLY and read_only.timeline.read_only_from == date(2027, 3, 5)


def test_existing_farm_past_the_cap_gets_30_days_from_launch(launched):
    fill_founding_slots(100, eat(2026, 1, 1))
    tenant = farm(eat(2026, 6, 1))
    state = state_at(tenant, eat(2027, 1, 1))
    assert not state.is_founding
    assert state.timeline.trial_last_day == LAUNCH + timedelta(days=29)


def test_exempt_tenants_are_not_counted_towards_the_cap(launched):
    fill_founding_slots(99, eat(2026, 1, 1))
    db.session.add(Tenant(name='Demo', is_demo=True, created_at=eat(2026, 1, 1)))
    db.session.commit()
    assert state_at(farm(eat(2026, 6, 1)), eat(2027, 1, 1)).is_founding


def test_a_new_farm_has_not_started_until_its_trial_is_granted(launched):
    tenant = farm(eat(2027, 3, 1))
    state = state_at(tenant, eat(2027, 3, 5))
    assert (state.status, state.timeline, state.days_left) == (Status.NOT_STARTED, None, None)
    assert state.refuses_writes and not state.is_read_only
    assert state.is_founding


def test_new_farm_trial_counts_from_the_verification_day(launched):
    inside = farm(eat(2027, 3, 1, 1, 0))      # created day 59 after launch: founding
    add_entry(inside, LedgerKind.TRIAL_GRANT, eat(2027, 3, 4), days=30)   # owner verified 3 days later
    outside = farm(eat(2027, 3, 2, 1, 0))     # day 60: not founding
    add_entry(outside, LedgerKind.TRIAL_GRANT, eat(2027, 3, 2), days=30)
    assert state_at(inside, eat(2027, 3, 5)).timeline.trial_last_day == date(2027, 3, 4) + timedelta(days=59)
    later = state_at(outside, eat(2027, 3, 5))
    assert not later.is_founding
    assert later.timeline.trial_last_day == date(2027, 3, 2) + timedelta(days=29)


def test_a_grant_at_0030_farm_time_counts_from_that_farm_day(launched):
    tenant = farm(eat(2027, 4, 29))
    add_entry(tenant, LedgerKind.TRIAL_GRANT, datetime(2027, 4, 30, 21, 30, tzinfo=timezone.utc), days=30)  # 05-01 00:30 EAT
    assert state_at(tenant, eat(2027, 5, 2)).timeline.trial_start == date(2027, 5, 1)


def test_a_payment_before_verification_covers_from_its_day_with_no_trial(launched):
    tenant = farm(eat(2027, 3, 1))
    add_entry(tenant, LedgerKind.PAYMENT, eat(2027, 3, 3), months=1, amount_kes=Decimal('1500'),
              quoted_amount_kes=Decimal('1500'))
    state = state_at(tenant, eat(2027, 3, 5))
    assert (state.status, state.timeline.trial_last_day) == (Status.ACTIVE, None)
    assert state.timeline.segments[0][0] == date(2027, 3, 3)


def test_a_farm_created_before_launch_keeps_the_derived_trial(launched):
    tenant = farm(eat(2026, 12, 1))
    state = state_at(tenant, eat(2027, 1, 5))
    assert (state.status, state.timeline.trial_start) == (Status.TRIAL, LAUNCH)


def test_exempt_tenants(launched):
    demo = farm(eat(2026, 1, 1), )
    demo.is_demo = True
    db.session.commit()
    assert state_at(demo, eat(2030, 1, 1)).status == Status.EXEMPT


# -- the ledger --------------------------------------------------------------------------------

def test_renewal_in_grace_keeps_every_day(launched):
    fill_founding_slots(100, eat(2026, 1, 1))
    tenant = farm(eat(2026, 6, 1))                      # trial to 2027-01-30
    add_entry(tenant, LedgerKind.PAYMENT, eat(2027, 2, 1), months=1, amount_kes=Decimal('1500'),
              quoted_amount_kes=Decimal('1500'))
    state = state_at(tenant, eat(2027, 2, 1))
    assert state.status == Status.ACTIVE
    assert state.timeline.period_last_day == date(2027, 2, 28)


def test_payment_after_read_only_starts_on_the_payment_day(launched):
    fill_founding_slots(100, eat(2026, 1, 1))
    tenant = farm(eat(2026, 6, 1))
    assert state_at(tenant, eat(2027, 2, 10)).status == Status.READ_ONLY
    add_entry(tenant, LedgerKind.PAYMENT, eat(2027, 2, 10), months=1, amount_kes=Decimal('1500'),
              quoted_amount_kes=Decimal('1500'))
    state = state_at(tenant, eat(2027, 2, 10))
    assert state.status == Status.ACTIVE
    assert state.timeline.period_last_day == date(2027, 3, 9)


def test_revoked_comp_no_longer_counts(launched):
    fill_founding_slots(100, eat(2026, 1, 1))
    tenant = farm(eat(2026, 6, 1))
    comp = add_entry(tenant, LedgerKind.COMP, eat(2027, 1, 5), days=20, reason='Pilot')
    assert state_at(tenant, eat(2027, 2, 10)).status == Status.ACTIVE
    add_entry(tenant, LedgerKind.REVOCATION, eat(2027, 2, 10), revokes_entry_id=comp.id, reason='Mistake')
    assert state_at(tenant, eat(2027, 2, 10)).status == Status.READ_ONLY


def test_credit_balance(launched):
    tenant = farm(eat(2026, 6, 1))
    add_entry(tenant, LedgerKind.PAYMENT, eat(2027, 1, 5), months=1, amount_kes=Decimal('2000'),
              quoted_amount_kes=Decimal('1500'))
    add_entry(tenant, LedgerKind.REFUND_NOTE, eat(2027, 1, 6), amount_kes=Decimal('200'), reason='Overpaid')
    assert state_at(tenant, eat(2027, 1, 7)).credit_balance_kes == Decimal('300')


# -- enrolment ---------------------------------------------------------------------------------

def test_one_trial_per_owner_phone(launched):
    with time_machine.travel(eat(2027, 2, 1), tick=False):
        first = make_tenant(name='First')
        assert service.grant_trial(first, '+254700000001').days == 30
        second = make_tenant(name='Second')
        assert service.grant_trial(second, '+254700000001').days == 0
        other = make_tenant(name='Other')
        assert service.grant_trial(other, '+254700000002').days == 30
        db.session.commit()
    stored = SubscriptionLedgerEntry.query.filter_by(tenant_id=first.id).one()
    assert '254700000001' not in (stored.trial_phone_hash or '')
    assert state_at(second, eat(2027, 2, 1)).status == Status.READ_ONLY


def test_signup_writes_no_trial_grant(client):
    response = client.post('/api/auth/register', json={
        'farm_name': 'Kamau Dairy', 'name': 'Wanjiru Kamau', 'phone_number': '+254711000111',
        'password': 'A-very-long-passphrase-2027',
    })
    assert response.status_code in (200, 201), response.get_json()
    tenant = Tenant.query.filter(Tenant.is_platform.is_(False)).order_by(Tenant.id.desc()).first()
    assert SubscriptionLedgerEntry.query.filter_by(tenant_id=tenant.id).count() == 0


# -- prices for the farm -----------------------------------------------------------------------

def test_quote_uses_active_cows_and_the_founding_lock(launched, monkeypatch):
    tenant = farm(eat(2026, 6, 1))
    for n in range(12):
        make_cow(tenant=tenant, tag_number=f'C-{n}')
    db.session.commit()
    with time_machine.travel(eat(2027, 1, 5), tick=False):
        first = service.quote(tenant, 1)
    assert (first.tier.name, first.active_cows, first.amount_kes) == (prices.MEDIUM, 12, Decimal('2500'))

    add_entry(tenant, LedgerKind.PAYMENT, eat(2027, 1, 5), months=12, amount_kes=Decimal('25000'),
              quoted_amount_kes=Decimal('25000'))
    launch = prices.launch_table()
    raised = prices.PriceTable(effective_from=date(2027, 6, 1), tiers=tuple(
        prices.Tier(t.name, t.min_cows, t.max_cows, t.monthly_kes * 2, t.yearly_kes * 2) for t in launch.tiers))
    monkeypatch.setattr(prices, 'PRICE_TABLES', (launch, raised))

    state = state_at(tenant, eat(2027, 7, 1))
    assert state.timeline.first_paid_day == date(2027, 3, 2)           # after the 60-day trial
    assert state.price_lock_last_day == date(2028, 3, 1)
    with time_machine.travel(eat(2028, 3, 1), tick=False):
        assert service.quote(tenant, 1).amount_kes == Decimal('2500')  # locked
    with time_machine.travel(eat(2028, 3, 2), tick=False):
        assert service.quote(tenant, 1).amount_kes == Decimal('5000')  # lock over: the new table
