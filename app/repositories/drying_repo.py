"""Reads for the question "has she dried by herself?", for a whole farm in a fixed number of queries."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Optional

from sqlalchemy import func

from app import db
from app.models.drying import StillMilkingAnswer
from app.models.supply import MilkLog
from app.utils.clock import local_date_sql


class DryingQuestionRepository:
    @staticmethod
    def last_recorded_days(tenant_id: int, cow_ids: Iterable[int], limit: int) -> dict[int, list[tuple[date, Decimal]]]:
        """Per cow: her last ``limit`` farm days with a milk record and that day's total, newest first."""
        day = local_date_sql(MilkLog.timestamp)
        totals = db.session.query(
            MilkLog.cow_id, day.label('day'), func.sum(MilkLog.amount_liters).label('litres'),
            func.row_number().over(partition_by=MilkLog.cow_id, order_by=day.desc()).label('position'),
        ).filter(MilkLog.tenant_id == tenant_id, MilkLog.cow_id.in_(list(cow_ids))).group_by(MilkLog.cow_id, day).subquery()
        rows = db.session.query(totals.c.cow_id, totals.c.day, totals.c.litres).filter(
            totals.c.position <= limit).order_by(totals.c.cow_id, totals.c.day.desc())
        days: dict[int, list] = {}
        for cow_id, recorded_on, litres in rows:
            days.setdefault(cow_id, []).append((recorded_on, litres))
        return days

    @staticmethod
    def days_with_milk(tenant_id: int, start: date, end: date) -> set[date]:
        """The farm days from ``start`` to ``end`` on which any cow's milk was recorded."""
        day = local_date_sql(MilkLog.timestamp)
        return {row.day for row in db.session.query(day.label('day')).filter(
            MilkLog.tenant_id == tenant_id, day >= start, day <= end).distinct()}

    @staticmethod
    def answers_since(tenant_id: int, since: datetime, cow_id: Optional[int] = None) -> dict[int, StillMilkingAnswer]:
        """The latest "still milking" answer per cow, given at ``since`` or later."""
        query = StillMilkingAnswer.query.filter(StillMilkingAnswer.tenant_id == tenant_id,
                                                StillMilkingAnswer.answered_at >= since)
        if cow_id is not None:
            query = query.filter(StillMilkingAnswer.cow_id == cow_id)
        return {answer.cow_id: answer for answer in query.order_by(StillMilkingAnswer.answered_at)}
