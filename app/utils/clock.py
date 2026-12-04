"""The app's one clock. Every "now" and "today" in app code comes from here.

* ``utc_now()``: the current instant, timezone-aware UTC. Timestamps are stored in UTC.
* ``farm_now()``: the same instant on the farm's wall clock (FARM_TIMEZONE, Africa/Nairobi).
* ``farm_today()``: the farm's calendar day. ``date.today()`` on a UTC server (Render) gave the
  previous day between 00:00 and 03:00 East Africa Time.
* Helpers to turn stored timestamps into farm dates and back, and the SQL expression for a
  farm-local date.

Calling ``date.today()``, ``datetime.now()``, ``datetime.utcnow()`` or ``datetime.today()``
anywhere else in app code is refused by tests/test_clock.py. Tests freeze time with
``time_machine.travel(...)``, which moves this clock with everything else.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app, has_app_context

DEFAULT_FARM_TIMEZONE = 'Africa/Nairobi'


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def naive_utc_now() -> datetime:
    """UTC without tzinfo, only for the legacy ``DateTime`` columns that store naive UTC
    (an aware value would be shifted by the database session's time zone)."""
    return utc_now().replace(tzinfo=None)


def farm_timezone() -> ZoneInfo:
    name = current_app.config.get('FARM_TIMEZONE', DEFAULT_FARM_TIMEZONE) if has_app_context() else DEFAULT_FARM_TIMEZONE
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return ZoneInfo(DEFAULT_FARM_TIMEZONE)


def farm_timezone_name() -> str:
    """IANA name of the zone actually in use, e.g. 'Africa/Nairobi'."""
    return farm_timezone().key


def farm_now() -> datetime:
    return utc_now().astimezone(farm_timezone())


def farm_today() -> date:
    return farm_now().date()


def farm_day_bounds(day: date) -> tuple[datetime, datetime]:
    """The farm's calendar day as a UTC half-open interval [start, end), for timestamp filters."""
    zone = farm_timezone()
    start = datetime.combine(day, datetime.min.time(), tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def farm_day_last_second(day: date) -> datetime:
    """The last second (23:59:59 farm time) of a farm day, in UTC: when a period ending that day ends."""
    return farm_day_bounds(day)[1] - timedelta(seconds=1)


def to_farm_time(value: datetime | None) -> datetime | None:
    """A stored timestamp (naive means UTC) on the farm's wall clock, for display.

    Never ``value.strftime`` a stored timestamp directly: the database session's time zone
    decides its offset (UTC on Neon), not the farm's.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(farm_timezone())


def to_farm_date(value: datetime | None) -> date | None:
    """The farm-local calendar date of a stored (UTC) timestamp."""
    local = to_farm_time(value)
    return local.date() if local is not None else None


def from_farm_wall_clock(value: datetime) -> datetime:
    """A naive time on the farm's wall clock (e.g. M-Pesa's TransactionDate, Nairobi time) as an
    aware UTC instant, for storing."""
    return value.replace(tzinfo=farm_timezone()).astimezone(timezone.utc)


def farm_timestamp_for(local_date: date, now: datetime | None = None) -> datetime:
    """An aware timestamp on ``local_date`` at the farm's current wall-clock time.

    Used when a user picks a calendar date for a record: combining the picked date
    with the UTC time of day would move entries made between 00:00 and 03:00 EAT
    onto the following local day.
    """
    now = now or utc_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    zone = farm_timezone()
    local_time = now.astimezone(zone).timetz().replace(tzinfo=None)
    return datetime.combine(local_date, local_time, tzinfo=zone).astimezone(timezone.utc)


def local_date_sql(column):
    """SQL expression for the farm-local date of a ``timestamptz`` column.

    ``timezone(text, timestamptz)`` is IMMUTABLE in PostgreSQL, so this exact
    expression is also usable in an index (see the period-totals migration).
    """
    from sqlalchemy import Date, cast, func, literal_column

    # Inlined as a constant (not a bind parameter) so the planner can match the
    # expression index. The name is a validated IANA key from ZoneInfo.
    zone_name = farm_timezone_name().replace("'", "''")
    return cast(func.timezone(literal_column(f"'{zone_name}'"), column), Date)
