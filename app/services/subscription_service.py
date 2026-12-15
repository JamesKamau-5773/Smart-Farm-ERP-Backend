"""A farm's subscription: its facts from the database, its status from the clock.

The farm (tenant) is billed, never its users; a cooperative is one tenant. The demo and the
platform tenant are exempt and never gated. With ``SUBSCRIPTION_LAUNCH_DATE`` unset, or before
that farm day, subscriptions have not started: ``state_for`` returns None and nothing is gated.

The timeline rules are in app/services/subscription_status.py and the prices in
app/services/subscription_prices.py; this module only gathers the facts they need.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import List, Optional

from flask import current_app, has_request_context, request
from sqlalchemy import func, or_, tuple_

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.tenant import Tenant
from app.services import subscription_prices as prices
from app.services.subscription_status import (
    FOUNDING_BONUS_DAYS, FOUNDING_CAP, FOUNDING_WINDOW_DAYS, TRIAL_DAYS, Coverage, Status, Timeline,
    build_timeline, price_lock_last_day, status_on,
)
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_day_bounds, farm_day_last_second, farm_today, to_farm_date, utc_now
from app.utils.secret_hashing import hash_secret

_TRIAL_PHONE_PURPOSE = 'subscription-trial-phone'
_CACHE_KEY = 'maziwa.subscription_state'
# Tenants created before created_at existed sort first (they are the oldest).
_EARLIEST = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class SubscriptionState:
    status: str
    days_left: Optional[int] = None
    timeline: Optional[Timeline] = None
    is_founding: bool = False
    credit_balance_kes: Decimal = Decimal('0')

    @property
    def is_read_only(self) -> bool:
        return self.status == Status.READ_ONLY

    @property
    def refuses_writes(self) -> bool:
        """READ_ONLY, or NOT_STARTED (the owner's phone is not verified yet)."""
        return self.status not in Status.WRITABLE

    @property
    def price_lock_last_day(self) -> Optional[date]:
        return price_lock_last_day(self.timeline, self.is_founding) if self.timeline else None


EXEMPT_STATE = SubscriptionState(status=Status.EXEMPT)


def launch_date() -> Optional[date]:
    value = current_app.config.get('SUBSCRIPTION_LAUNCH_DATE')
    if isinstance(value, str):
        value = date.fromisoformat(value) if value.strip() else None
    return value


def has_started(today: Optional[date] = None) -> bool:
    launch = launch_date()
    return launch is not None and (today or farm_today()) >= launch


def is_exempt(tenant: Tenant) -> bool:
    return bool(tenant.is_demo or tenant.is_platform)


def _exempt_filter():
    return Tenant.is_demo.is_(False) & Tenant.is_platform.is_(False)


def is_founding(tenant: Tenant, launch: date) -> bool:
    """Created before the launch or within 60 days after it, and among the first 100 non-exempt
    farms (by creation). Stable: tenants are never deleted and the exempt flags never change."""
    if is_exempt(tenant):
        return False
    created = to_farm_date(tenant.created_at)
    if created is not None and created >= launch + timedelta(days=FOUNDING_WINDOW_DAYS):
        return False
    created_key = func.coalesce(Tenant.created_at, _EARLIEST)
    earlier = db.session.query(func.count(Tenant.id)).filter(
        _exempt_filter(),
        tuple_(created_key, Tenant.id) < tuple_(tenant.created_at or _EARLIEST, tenant.id),
    ).scalar()
    return earlier < FOUNDING_CAP


def ledger(tenant_id: int) -> List[SubscriptionLedgerEntry]:
    return SubscriptionLedgerEntry.query.filter_by(tenant_id=tenant_id).order_by(
        SubscriptionLedgerEntry.effective_at, SubscriptionLedgerEntry.id).all()


def revoked_ids(entries) -> set:
    return {entry.revokes_entry_id for entry in entries if entry.kind == LedgerKind.REVOCATION}


def trial_grant(entries) -> Optional[SubscriptionLedgerEntry]:
    return next((entry for entry in entries if entry.kind == LedgerKind.TRIAL_GRANT), None)


def created_before_launch(tenant: Tenant, launch: Optional[date]) -> bool:
    """Farms created before the launch day (all of them while no launch is set) have a trial
    derived from the launch and never a grant row."""
    created = to_farm_date(tenant.created_at)
    return launch is None or created is None or created < launch


def trial_days_for(tenant: Tenant, entries, founding: bool) -> int:
    grant = trial_grant(entries)
    # A farm created before the launch has no grant row: the standard trial.
    days = TRIAL_DAYS if grant is None else int(grant.days or 0)
    return days + FOUNDING_BONUS_DAYS if days > 0 and founding else days


def credit_balance(entries) -> Decimal:
    """Paid beyond the quote, less what was refunded (revoked payments excluded)."""
    revoked = revoked_ids(entries)
    balance = Decimal('0')
    for entry in entries:
        if entry.id in revoked:
            continue
        if entry.kind == LedgerKind.PAYMENT:
            balance += Decimal(entry.amount_kes or 0) - Decimal(entry.quoted_amount_kes or 0)
        elif entry.kind == LedgerKind.REFUND_NOTE:
            balance -= Decimal(entry.amount_kes or 0)
    return balance


def compute_state(tenant: Tenant, *, today: Optional[date] = None) -> Optional[SubscriptionState]:
    """The farm's state now (not cached). None when subscriptions have not started."""
    today = today or farm_today()
    if not has_started(today):
        return None
    if is_exempt(tenant):
        return EXEMPT_STATE
    launch = launch_date()
    founding = is_founding(tenant, launch)
    entries = ledger(tenant.id)
    revoked = revoked_ids(entries)
    created = to_farm_date(tenant.created_at) or launch
    coverage = [
        Coverage(day=to_farm_date(entry.effective_at), months=entry.months, days=entry.days,
                 is_payment=entry.kind == LedgerKind.PAYMENT)
        for entry in entries
        if entry.kind in LedgerKind.REVOCABLE and entry.id not in revoked
    ]
    grant = trial_grant(entries)
    if grant is None and not created_before_launch(tenant, launch):
        # The trial starts when the owner's phone is verified. A payment or comp before that
        # covers the farm from the day it is made, with no trial.
        if not coverage:
            return SubscriptionState(status=Status.NOT_STARTED, is_founding=founding)
        trial_start, trial_days = created, 0
    else:
        trial_start = max(to_farm_date(grant.effective_at), launch) if grant is not None else max(created, launch)
        trial_days = trial_days_for(tenant, entries, founding)
    timeline = build_timeline(trial_start=trial_start, trial_days=trial_days, coverage=coverage)
    status, days_left = status_on(timeline, today)
    return SubscriptionState(status=status, days_left=days_left, timeline=timeline, is_founding=founding,
                             credit_balance_kes=credit_balance(entries))


def state_for(tenant: Optional[Tenant]) -> Optional[SubscriptionState]:
    """``compute_state``, computed once per request (the gate, the capability rule and the session
    payload all ask)."""
    if tenant is None:
        return None
    if not has_request_context():
        return compute_state(tenant)
    cache = request.environ.setdefault(_CACHE_KEY, {})
    if tenant.id not in cache:
        cache[tenant.id] = compute_state(tenant)
    return cache[tenant.id]


def iso_instant(value: Optional[datetime]) -> Optional[str]:
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z') if value else None


def read_only_since(state: SubscriptionState) -> Optional[str]:
    """When READ_ONLY began (the start of its first farm day, UTC), or None when not READ_ONLY."""
    if not state.is_read_only or state.timeline is None:
        return None
    return iso_instant(farm_day_bounds(state.timeline.read_only_from)[0])


def is_read_only(tenant: Optional[Tenant]) -> bool:
    state = state_for(tenant)
    return state is not None and state.is_read_only


def refuses_writes(tenant: Optional[Tenant]) -> bool:
    """Whether this farm's records may not be changed now: READ_ONLY or NOT_STARTED."""
    state = state_for(tenant)
    return state is not None and state.refuses_writes


# -- prices ------------------------------------------------------------------------------------

def active_cows(tenant_id: int) -> int:
    """The billing count that sets the tier: the farm's animals on the herd register
    (``Cow.in_herd``), calves included. Sold, dead and archived animals never count."""
    from app.models.livestock import Cow

    return Cow.query.filter(Cow.tenant_id == tenant_id, Cow.in_herd).count()


def price_table_for(state: Optional[SubscriptionState], day: date) -> prices.PriceTable:
    """The launch table while a founding farm's price lock holds (or before its first payment),
    otherwise the table in effect that day."""
    if state is not None and state.is_founding:
        lock_last = state.price_lock_last_day
        if lock_last is None or day <= lock_last:
            return prices.launch_table()
    return prices.table_on(day)


@dataclass(frozen=True)
class Quote:
    tier: prices.Tier
    active_cows: int
    months: int
    amount_kes: Decimal
    table: prices.PriceTable


def quote(tenant: Tenant, months: int, *, day: Optional[date] = None) -> Quote:
    """What ``months`` months cost this farm on ``day``: tier from its active cows now."""
    day = day or farm_today()
    table = price_table_for(compute_state(tenant, today=day), day)
    cows = active_cows(tenant.id)
    tier = table.tier_for(cows)
    return Quote(tier=tier, active_cows=cows, months=months, amount_kes=prices.quote_kes(tier, months), table=table)


def frozen_quote(*, price_table_date: date, tier: str, active_cows: int, months: int, amount_kes) -> Quote:
    """A quote frozen earlier (on an STK request or a payment claim): its price table, tier and
    active animals as they were, so a later herd or price change is ignored."""
    table = prices.table_on(price_table_date)
    return Quote(tier=table.tier(tier), active_cows=active_cows, months=months, amount_kes=Decimal(amount_kes),
                 table=table)


def months_for_plan(plan) -> int:
    """The months a plan buys (MONTHLY 1, YEARLY 12), or a 400 naming the ``plan`` field."""
    months = prices.PLAN_MONTHS.get(plan if isinstance(plan, str) else None)
    if months is None:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'plan must be MONTHLY or YEARLY.', 400, fields={'plan': 'invalid'})
    return months


def last_plan(tenant_id: int) -> Optional[str]:
    """The plan of the farm's last payment that stands (not revoked), or None."""
    entries = ledger(tenant_id)
    revoked = revoked_ids(entries)
    payment = next((entry for entry in reversed(entries)
                    if entry.kind == LedgerKind.PAYMENT and entry.id not in revoked), None)
    return prices.plan_for_months(payment.months) if payment else None


# -- the session payload -------------------------------------------------------------------------

PAYLOAD_FIELDS = (
    'status', 'farm_code', 'tier', 'active_cows', 'trial_ends_at', 'period_ends_at', 'grace_ends_at', 'read_only_since',
    'days_left', 'is_founding', 'price_lock_until', 'monthly_price_kes', 'yearly_price_kes', 'credit_balance_kes',
    'last_plan',
)


def _day_end(day: Optional[date]) -> Optional[str]:
    return iso_instant(farm_day_last_second(day)) if day else None


def json_kes(amount: Decimal):
    """A KES amount for JSON: an int when whole."""
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def describe(tenant: Optional[Tenant]) -> Optional[dict]:
    """The ``subscription`` object of the session payload: None before subscriptions start, only
    ``status`` for an exempt tenant. Instants are UTC (a period ends at 23:59:59 farm time on its
    last day); ``days_left`` counts farm days, today included; prices are what this farm would pay
    today (its founding price lock applied)."""
    state = state_for(tenant)
    if state is None:
        return None
    if state.status == Status.EXEMPT:
        return {**dict.fromkeys(PAYLOAD_FIELDS), 'status': Status.EXEMPT}
    cows = active_cows(tenant.id)
    tier = price_table_for(state, farm_today()).tier_for(cows)
    timeline = state.timeline   # None while NOT_STARTED: no dates yet
    return {
        'status': state.status,
        'farm_code': tenant.farm_code,   # the M-Pesa account reference
        'tier': tier.name,
        'active_cows': cows,
        'trial_ends_at': _day_end(timeline.trial_last_day) if timeline else None,
        'period_ends_at': _day_end(timeline.period_last_day) if timeline else None,
        'grace_ends_at': _day_end(timeline.grace_last_day) if timeline else None,
        'read_only_since': read_only_since(state),
        'days_left': state.days_left,
        'is_founding': state.is_founding,
        'price_lock_until': _day_end(state.price_lock_last_day),
        'monthly_price_kes': json_kes(tier.monthly_kes),
        'yearly_price_kes': json_kes(tier.yearly_kes),
        'credit_balance_kes': json_kes(state.credit_balance_kes),
        'last_plan': last_plan(tenant.id),   # MONTHLY or YEARLY: the plan of the last payment
    }


# -- enrolment ---------------------------------------------------------------------------------

def trial_phone_hash(phone_e164: str) -> str:
    return hash_secret(phone_e164, purpose=_TRIAL_PHONE_PURPOSE)


def tenant_owner_id(tenant_id: int) -> Optional[int]:
    """The workspace's owner: the first account created in the tenant (lowest id)."""
    from app.models.user import User

    return db.session.query(func.min(User.id)).filter(User.tenant_id == tenant_id).scalar()


def grant_trial_on_phone_verified(user, *, verified_at: Optional[datetime] = None) -> Optional[SubscriptionLedgerEntry]:
    """Called when ``user``'s phone has just been verified (the caller commits), or by
    ``flask subscription backfill-trials`` with the time it was verified. Writes the farm's trial
    grant, counting from ``verified_at`` (default now), when ``user`` is its owner and the farm,
    created on or after the launch, has none yet. A farm created before the launch never gets one
    (its trial is derived)."""
    tenant = db.session.get(Tenant, user.tenant_id)
    if tenant is None or is_exempt(tenant) or created_before_launch(tenant, launch_date()):
        return None
    if tenant_owner_id(tenant.id) != user.id:
        return None
    if db.session.query(SubscriptionLedgerEntry.id).filter_by(
            tenant_id=tenant.id, kind=LedgerKind.TRIAL_GRANT).first() is not None:
        return None
    return grant_trial(tenant, user.phone_number, effective_at=verified_at)


def grant_trial(tenant: Tenant, owner_phone: str, *,
                effective_at: Optional[datetime] = None) -> Optional[SubscriptionLedgerEntry]:
    """Records the farm's trial from ``effective_at``, default now (the caller commits): 30 days
    (the founding bonus is added when the status is computed), or none when the owner's
    verified phone already had a trial on another farm. Exempt tenants get no entry. A phone is
    never stored, only its keyed hash."""
    if is_exempt(tenant):
        return None
    phone_hash = trial_phone_hash(owner_phone) if owner_phone else None
    already = phone_hash is not None and db.session.query(SubscriptionLedgerEntry.id).filter(
        SubscriptionLedgerEntry.kind == LedgerKind.TRIAL_GRANT,
        SubscriptionLedgerEntry.trial_phone_hash == phone_hash,
        SubscriptionLedgerEntry.tenant_id != tenant.id,
        or_(SubscriptionLedgerEntry.days > 0, SubscriptionLedgerEntry.days.is_(None)),
    ).first() is not None
    entry = SubscriptionLedgerEntry(
        tenant_id=tenant.id, kind=LedgerKind.TRIAL_GRANT, days=0 if already else TRIAL_DAYS,
        trial_phone_hash=phone_hash, reason='phone_already_had_trial' if already else None,
        effective_at=effective_at or utc_now(),
    )
    db.session.add(entry)
    db.session.flush()
    return entry
