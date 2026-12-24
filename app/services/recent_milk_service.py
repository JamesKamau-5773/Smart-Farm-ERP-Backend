"""Owner of a cow's recent milk: yesterday's litres and her average a day over the last seven days.

The average is over the days that have a record, and their number goes with it: a day nobody recorded is
unknown, not 0. Every figure without a record is None. Today is left out, because it is not finished.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Optional

from app.repositories.supply_repo import MilkRepository
from app.utils.clock import farm_today

WINDOW_DAYS = 7


@dataclass(frozen=True)
class RecentMilk:
    yesterday: Optional[float] = None
    average: Optional[float] = None
    recorded_days: int = 0


class RecentMilkService:
    @staticmethod
    def for_cows(tenant_id: int, cow_ids: Iterable[int], today: Optional[date] = None) -> dict[int, RecentMilk]:
        """One query however many cows are asked for; every cow asked for is in the answer."""
        today, cow_ids = today or farm_today(), list(cow_ids)
        yesterday = today - timedelta(days=1)
        totals: dict[int, dict] = {cow_id: {} for cow_id in cow_ids}
        for cow_id, day, litres in MilkRepository.daily_totals(
                tenant_id, cow_ids, today - timedelta(days=WINDOW_DAYS), yesterday):
            totals[cow_id][day] = litres
        return {cow_id: RecentMilkService._figures(days, yesterday) for cow_id, days in totals.items()}

    @classmethod
    def for_cow(cls, tenant_id: int, cow_id: int) -> RecentMilk:
        return cls.for_cows(tenant_id, [cow_id])[cow_id]

    @staticmethod
    def _figures(days: dict, yesterday: date) -> RecentMilk:
        if not days:
            return RecentMilk()
        return RecentMilk(
            yesterday=round(float(days[yesterday]), 2) if yesterday in days else None,
            average=round(float(sum(days.values()) / len(days)), 2),
            recorded_days=len(days),
        )
