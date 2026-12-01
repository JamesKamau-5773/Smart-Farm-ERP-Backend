"""A farm's subscription timeline from its facts: pure functions, no database, no clock.

Rules (every day is a farm day, Africa/Nairobi; app/utils/clock.py turns them into instants):

* The trial covers ``trial_days`` days from ``trial_start``: for a farm created before the launch,
  the launch day; for a farm created on or after it, the farm day its owner's phone was verified
  (until then the farm is NOT_STARTED: it can be viewed, not changed). A farm whose owner's phone
  already had a trial has none: it is READ_ONLY from that day until a payment or comp, with no
  grace.
* A period ends at the end (23:59:59) of its last day. GRACE then lasts ``GRACE_DAYS`` days,
  fully writable. After that the farm is READ_ONLY.
* A payment (months) or comp (days) made before READ_ONLY starts (during a period or its grace)
  extends from the current period's end, so nothing is lost. Once READ_ONLY has started it runs
  from the day it is made.

Statuses are computed at request time; no job flips them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, List, Optional, Tuple

from dateutil.relativedelta import relativedelta

TRIAL_DAYS = 30
FOUNDING_BONUS_DAYS = 30
FOUNDING_WINDOW_DAYS = 60     # farms created within 60 days after launch (and every earlier farm)
FOUNDING_CAP = 100            # ... capped at the first 100 non-exempt farms
PRICE_LOCK_MONTHS = 12        # founding farms keep the launch price 12 months from their first paid period
GRACE_DAYS = 3
COMP_MAX_DAYS = 90


class Status:
    EXEMPT = 'EXEMPT'
    TRIAL = 'TRIAL'
    ACTIVE = 'ACTIVE'
    GRACE = 'GRACE'
    READ_ONLY = 'READ_ONLY'
    # Created on or after the launch, and its owner's phone is not verified yet: no trial has
    # started, and nothing can be changed until it does.
    NOT_STARTED = 'NOT_STARTED'

    WRITABLE = frozenset({EXEMPT, TRIAL, ACTIVE, GRACE})


@dataclass(frozen=True)
class Coverage:
    """A payment (months) or comp (days) counted from farm day ``day``."""
    day: date
    months: Optional[int] = None
    days: Optional[int] = None
    is_payment: bool = False

    def last_day_from(self, start: date) -> date:
        if self.months:
            # A month runs to the day before the same day next month; from a day the target
            # month lacks (31 January) it runs to that month's end (28 February).
            same_day = start + relativedelta(months=self.months)
            return same_day if same_day.day != start.day else same_day - timedelta(days=1)
        return start + timedelta(days=self.days or 0) - timedelta(days=1)


@dataclass(frozen=True)
class Timeline:
    trial_start: date
    trial_last_day: Optional[date]    # None: no trial
    period_last_day: Optional[date]   # the last day covered (trial, paid or comp); None: never covered
    first_paid_day: Optional[date]    # the first day of the first paid period
    segments: Tuple[Tuple[date, date, str], ...]  # (first day, last day, TRIAL or ACTIVE)

    @property
    def grace_last_day(self) -> Optional[date]:
        return self.period_last_day + timedelta(days=GRACE_DAYS) if self.period_last_day else None

    @property
    def read_only_from(self) -> date:
        """The first READ_ONLY day if nothing more is paid."""
        return self.grace_last_day + timedelta(days=1) if self.grace_last_day else self.trial_start


def build_timeline(*, trial_start: date, trial_days: int, coverage: Iterable[Coverage]) -> Timeline:
    segments: List[Tuple[date, date, str]] = []
    trial_last_day = None
    end: Optional[date] = None
    if trial_days > 0:
        trial_last_day = trial_start + timedelta(days=trial_days - 1)
        segments.append((trial_start, trial_last_day, Status.TRIAL))
        end = trial_last_day

    first_paid_day = None
    for item in sorted(coverage, key=lambda c: c.day):
        read_only_from = end + timedelta(days=GRACE_DAYS + 1) if end else trial_start
        start = end + timedelta(days=1) if end and item.day < read_only_from else max(item.day, trial_start)
        last = item.last_day_from(start)
        segments.append((start, last, Status.ACTIVE))
        end = last
        if item.is_payment and first_paid_day is None:
            first_paid_day = start

    return Timeline(trial_start=trial_start, trial_last_day=trial_last_day, period_last_day=end,
                    first_paid_day=first_paid_day, segments=tuple(segments))


def status_on(timeline: Timeline, today: date) -> Tuple[str, int]:
    """(status, days_left) on farm day ``today``. days_left counts farm days, today included,
    until the period (TRIAL, ACTIVE) or the grace (GRACE) ends; 0 when READ_ONLY."""
    end = timeline.period_last_day
    if end is not None and today <= end:
        source = next((kind for first, last, kind in timeline.segments if first <= today <= last), Status.ACTIVE)
        return source, (end - today).days + 1
    grace_last = timeline.grace_last_day
    if grace_last is not None and today <= grace_last:
        return Status.GRACE, (grace_last - today).days + 1
    return Status.READ_ONLY, 0


def price_lock_last_day(timeline: Timeline, is_founding: bool) -> Optional[date]:
    if not is_founding or timeline.first_paid_day is None:
        return None
    return Coverage(day=timeline.first_paid_day, months=PRICE_LOCK_MONTHS).last_day_from(timeline.first_paid_day)
