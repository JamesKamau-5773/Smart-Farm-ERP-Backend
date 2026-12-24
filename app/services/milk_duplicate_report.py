"""Milk records saved more than once for the same cow, milking date and session. Only reads."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import groupby
from typing import Optional

from sqlalchemy import func, tuple_

from app import db
from app.models.livestock import Cow
from app.models.supply import MilkLog, MilkSession
from app.models.tenant import Tenant
from app.utils.clock import local_date_sql, to_farm_time


@dataclass(frozen=True)
class DuplicateRecord:
    id: int
    litres: Decimal
    # The milking date at the farm time of day the record was saved. The day it was saved is not stored.
    saved_at: datetime
    source: str
    status: str


@dataclass(frozen=True)
class DuplicateSet:
    tenant_id: int
    farm: str
    cow_id: int
    cow: str
    milking_date: date
    session: str
    records: tuple[DuplicateRecord, ...]


def duplicate_sets(tenant_id: Optional[int] = None) -> list[DuplicateSet]:
    """Every farm's sets, or one farm's. An operator report: no route calls it."""
    day, session = local_date_sql(MilkLog.timestamp), func.lower(func.trim(MilkLog.session))
    slot = (MilkLog.tenant_id, MilkLog.cow_id, day, session)
    taken_twice = db.session.query(*slot).group_by(*slot).having(func.count(MilkLog.id) > 1)
    rows = (
        db.session.query(MilkLog, day, session, Cow.name, Cow.tag_number, Tenant.name)
        .join(Cow, (Cow.id == MilkLog.cow_id) & (Cow.tenant_id == MilkLog.tenant_id))
        .join(Tenant, Tenant.id == MilkLog.tenant_id)
        .filter(tuple_(*slot).in_(taken_twice))
        .order_by(*slot, MilkLog.id)
    )
    if tenant_id is not None:
        rows = rows.filter(MilkLog.tenant_id == tenant_id)
    return [_set(key, list(members)) for key, members in
            groupby(rows, key=lambda row: (row[0].tenant_id, row[0].cow_id, row[1], row[2]))]


def _set(key: tuple, rows: list) -> DuplicateSet:
    tenant_id, cow_id, day, session = key
    cow_name, tag, farm = rows[0][3:]
    return DuplicateSet(
        tenant_id=tenant_id, farm=farm, cow_id=cow_id, cow=f'{cow_name or "-"} ({tag})',
        milking_date=day, session=MilkSession.normalize(session) or session,
        records=tuple(DuplicateRecord(log.id, log.amount_liters, to_farm_time(log.timestamp), log.source, log.status)
                      for log, *_ in rows))
