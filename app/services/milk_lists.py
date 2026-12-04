"""The milk lists: the summary both lists send, and one row per cow per farm day (BR-034).

``GET /api/production/yield`` lists milkings; ``GET /api/production/yield/daily`` lists cow-days.
Both take the same filters (app/schemas/production_filters.py) and send the same ``summary``.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, timedelta
from decimal import Decimal
from typing import Callable

from sqlalchemy import func, tuple_

from app import db
from app.models.livestock import Cow
from app.models.supply import MilkLog, MilkSession
from app.repositories.production_query import apply_production_filters, milk_local_date, milk_status_sql
from app.services.milk_row_context import milk_row_context
from app.services.production_service import ProductionService
from app.utils.clock import to_farm_date
from app.services.period_resolver import bucket_keys

# The day's status is its most serious session's.
_SEVERITY = (MilkLog.STATUS_ISOLATED, MilkLog.STATUS_FLAGGED, MilkLog.STATUS_RECORDED, MilkLog.STATUS_VERIFIED)
_ONE_DP = Decimal('0.1')
# The daily list's slim session entry (BR-048, ``view=slim``): what the Production Log reads. The
# cow-day already carries the cow, bucket and day; averages, flags and people's ids aren't shown.
SLIM_SESSION_FIELDS = ('id', 'litres', 'record_count', 'status', 'timestamp', 'milker_id', 'milker_name',
                       'recorded_by', 'recorded_by_name', 'recorded_by_is_milker', 'recorded_via',
                       'verified_at', 'verified_by_name')


def day_status(statuses) -> str:
    """A cow-day's status: its most serious session's."""
    return next(status for status in _SEVERITY if status in statuses)


def cow_day_status(tenant_id: int, cow_id: int, day: date) -> str | None:
    """The status ``/production/yield/daily`` sends for this cow on this farm day (BR-047); None
    when the day has no milking."""
    statuses = {
        status for (status,) in db.session.query(milk_status_sql()).filter(
            MilkLog.tenant_id == tenant_id, MilkLog.cow_id == cow_id, milk_local_date() == day,
        )
    }
    return day_status(statuses) if statuses else None


def litres(value) -> str | None:
    """A litre figure as a 1-dp decimal string (BR-034), or None."""
    return None if value is None else str(Decimal(str(value)).quantize(_ONE_DP))


def list_summary(scope, filters) -> dict:
    """Counts and volume of the milkings the filters match, by status and by session."""
    status_expr = milk_status_sql()
    counts_query = apply_production_filters(
        db.session.query(status_expr, func.count(MilkLog.id), func.coalesce(func.sum(MilkLog.amount_liters), 0)),
        scope, filters,
    ).group_by(status_expr)
    status_counts = {status: 0 for status in MilkLog.STATUSES}
    total_volume = 0.0
    for status, count, volume in counts_query.all():
        status_counts[status] = count
        total_volume += float(volume or 0)
    return {
        'total_records': sum(status_counts.values()),
        'verified_count': status_counts[MilkLog.STATUS_VERIFIED],
        'recorded_count': status_counts[MilkLog.STATUS_RECORDED],
        'flagged_count': status_counts[MilkLog.STATUS_FLAGGED],
        'isolated_count': status_counts[MilkLog.STATUS_ISOLATED],
        'total_volume': total_volume,
        # Older aliases. "Pending" means recorded but not yet verified.
        'pending_count': status_counts[MilkLog.STATUS_RECORDED],
        'totalVolume': total_volume,
        'verifiedEntries': status_counts[MilkLog.STATUS_VERIFIED],
        'pendingEntries': status_counts[MilkLog.STATUS_RECORDED],
        'flaggedEntries': status_counts[MilkLog.STATUS_FLAGGED],
        # Records per session, so a session the farm no longer milks still shows when old records have it.
        'session_counts': session_counts(scope, filters),
    }


def session_counts(scope, filters) -> dict:
    key = func.lower(func.trim(MilkLog.session))
    counts = {session: 0 for session in MilkSession.ALL}
    for raw, count in apply_production_filters(db.session.query(key, func.count(MilkLog.id)), scope, filters).group_by(key):
        session = MilkSession.normalize(raw)
        if session:
            counts[session] += count
    return counts


def daily_page(scope, filters, *, page: int, per_page: int, farm_sessions: list,
               serialize_log: Callable, slim: bool = False) -> tuple[list, object]:
    """``(rows, pagination)``: one row per (farm day, cow) with a milking the filters match, newest
    day first, then by tag. Each row shows the whole day, whatever the session or status filter.
    ``slim``: each session entry is ``SLIM_SESSION_FIELDS`` only, and the row leaves out
    ``milker_names`` (BR-048); the records' own averages, which it doesn't send, aren't worked out."""
    day = milk_local_date()
    pairs = (
        apply_production_filters(db.session.query(day.label('day'), MilkLog.cow_id), scope, filters)
        .join(Cow, Cow.id == MilkLog.cow_id)
        .group_by(day, MilkLog.cow_id, Cow.tag_number)
        .order_by(day.desc(), Cow.tag_number, MilkLog.cow_id)
        .paginate(page=page, per_page=per_page, error_out=False)
    )
    keys = [(row.day, row.cow_id) for row in pairs.items]
    if not keys:
        return [], pairs

    logs = (
        db.session.query(MilkLog, Cow.tag_number, Cow.name)
        .join(Cow, Cow.id == MilkLog.cow_id)
        .filter(MilkLog.tenant_id == scope.tenant_id, tuple_(day, MilkLog.cow_id).in_(keys))
        .order_by(MilkLog.timestamp)
        .all()
    )
    context = milk_row_context([log for log, _, _ in logs], with_averages=not slim)
    by_key: dict[tuple, list] = {}
    for log, tag, name in logs:
        by_key.setdefault((to_farm_date(log.timestamp), log.cow_id), []).append((log, tag, name))
    averages = _daily_averages(scope.tenant_id, keys)

    rows = []
    for key in keys:
        entries = by_key.get(key, [])
        if entries:
            rows.append(_row(key, entries, context, averages.get(key), farm_sessions, serialize_log, slim))
    return rows, pairs


def _row(key, entries, context, average, farm_sessions, serialize_log, slim) -> dict:
    day, cow_id = key
    _, cow_tag, cow_name = entries[0]
    sessions = {session: None for session in farm_sessions}
    total = Decimal('0')
    statuses, milkers, any_drop = [], [], False
    for log, tag, name in entries:  # oldest first: a later duplicate of a session replaces an earlier one
        full = _session_entry(serialize_log(log, cow_tag=tag, cow_name=name, context=context.get(log.id)))
        entry = {field: full.get(field) for field in SLIM_SESSION_FIELDS} if slim else full
        slot = MilkSession.normalize(log.session) or log.session
        # Records in this slot: 1, or more for duplicates saved before they were refused. The entry
        # shows the latest; total_litres counts them all.
        entry['record_count'] = (sessions[slot]['record_count'] + 1) if sessions.get(slot) else 1
        sessions[slot] = entry
        total += Decimal(str(log.amount_liters))
        statuses.append(full['status'])
        any_drop = any_drop or full['significant_drop']
        if full['milker_name'] and full['milker_name'] not in milkers:
            milkers.append(full['milker_name'])
    row = {
        'key': f'{day.isoformat()}|{cow_id}',
        'cow_id': cow_id,
        'cow_tag': cow_tag,
        'cow_name': cow_name,
        'day': day.isoformat(),
        'bucket': bucket_keys(day),
        # A key per farm session (null without a record) and per other session with a record that
        # day. JSON keys carry no order: the client orders columns by milking_sessions.
        'sessions': sessions,
        'total_litres': litres(total),
        # Against the cow's average daily total over the drop rule's window (BR-026's days).
        'avg_litres': litres(average),
        'vs_avg_litres': litres(total - average) if average is not None else None,
        # The milk-drop rule's own verdict: true when it flagged any of the day's milkings.
        'significant_drop': any_drop,
        'status': day_status(statuses),
    }
    if not slim:
        row['milker_names'] = milkers
    return row


def _session_entry(row: dict) -> dict:
    """A milk list row, with its litre figures as 1-dp strings and ``litres`` in place of ``amount``."""
    entry = {key: value for key, value in row.items() if key != 'amount'}
    entry['litres'] = litres(row['amount'])
    entry['avg_litres'] = litres(row.get('avg_litres'))
    entry['vs_avg_litres'] = litres(row.get('vs_avg_litres'))
    return entry


def _daily_averages(tenant_id: int, keys: list) -> dict[tuple, Decimal]:
    """Per (day, cow): the cow's average daily total over the window's days before ``day`` that
    have records; missing when there are none."""
    window = timedelta(days=ProductionService.ANOMALY_WINDOW_DAYS)
    day = milk_local_date()
    first: date = min(d for d, _ in keys) - window
    last: date = max(d for d, _ in keys)
    totals = (
        db.session.query(MilkLog.cow_id, day.label('day'), func.sum(MilkLog.amount_liters))
        .filter(MilkLog.tenant_id == tenant_id, MilkLog.cow_id.in_({cow for _, cow in keys}),
                day >= first, day < last)
        .group_by(MilkLog.cow_id, day)
        .order_by(MilkLog.cow_id, day)
        .all()
    )
    history: dict[int, tuple[list, list]] = {}
    for cow_id, total_day, amount in totals:
        days, sums = history.setdefault(cow_id, ([], [Decimal('0')]))
        days.append(total_day)
        sums.append(sums[-1] + Decimal(str(amount)))
    averages = {}
    for key in keys:
        target, cow_id = key
        days, sums = history.get(cow_id, ([], [Decimal('0')]))
        start, end = bisect_left(days, target - window), bisect_left(days, target)
        if end > start:
            averages[key] = (sums[end] - sums[start]) / (end - start)
    return averages
