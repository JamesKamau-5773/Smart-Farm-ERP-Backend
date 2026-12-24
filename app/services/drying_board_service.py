"""The farm's drying list: cows near or past their day to dry, and cows in question, with counts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from app.models.livestock import Cow
from app.services.drying_question_service import MISSING_RECORDS, SUSPECTED_DRY, DryingQuestionService
from app.services.drying_schedule_service import (
    DUE, NO_CALVING_DATE, OVERDUE, UPCOMING, Drying, DryingScheduleService,
)
from app.services.farm_settings_service import FarmSettingsService
from app.services.milking_status_service import MilkingStatusService
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_today

TO_DRY_STATES = (UPCOMING, DUE, OVERDUE)
STATES = (*TO_DRY_STATES, NO_CALVING_DATE, SUSPECTED_DRY, MISSING_RECORDS)


@dataclass(frozen=True)
class DryingRow:
    cow: Cow
    drying: Drying
    question: Optional[str]
    last_milk_date: Optional[date]

    @property
    def states(self) -> set:
        """Her day to dry and the question are separate, so a cow can be in two states."""
        return {self.drying.state, self.question} & set(STATES)


class DryingBoardService:
    @staticmethod
    def scheduled(tenant_id: int, today: Optional[date] = None) -> list[tuple[Cow, Drying]]:
        """Every cow in milk with when to dry her."""
        farm_days = FarmSettingsService.days_to_dry(tenant_id)
        return [(cow, DryingScheduleService.compute(cow, today=today, farm_days=farm_days))
                for cow in MilkingStatusService.in_milk_on_farm(tenant_id)]

    @classmethod
    def rows(cls, tenant_id: int) -> list[DryingRow]:
        """The cows in any of the states: the most overdue first, undated ones last."""
        today = farm_today()
        scheduled = cls.scheduled(tenant_id, today)
        facts = DryingQuestionService.for_cows(tenant_id, [cow for cow, _ in scheduled], today)
        rows = [DryingRow(cow, drying, facts[cow.id].question, facts[cow.id].last_milk_date)
                for cow, drying in scheduled]
        return sorted((row for row in rows if row.states),
                      key=lambda row: (row.drying.due_date or date.max, row.cow.tag_number, row.cow.id))

    @staticmethod
    def count(rows: list[DryingRow]) -> dict:
        """Cows per state, and ``to_dry``: those with a day to dry that is near, today or past, each counted once."""
        return {**{state: sum(state in row.states for row in rows) for state in STATES},
                'to_dry': sum(row.drying.state in TO_DRY_STATES for row in rows)}

    @staticmethod
    def parse_state(raw: Optional[str]) -> Optional[str]:
        if not raw:
            return None
        if raw not in STATES:
            raise ApiError(ErrorCode.VALIDATION_ERROR, f"state must be one of {', '.join(STATES)}.", 400,
                           fields={'state': 'invalid'})
        return raw

    @classmethod
    def page(cls, tenant_id: int, state: Optional[str], page: int, per_page: int) -> dict:
        rows = cls.rows(tenant_id)
        matching = [row for row in rows if state is None or state in row.states]
        return {
            'items': [cls._serialize(row) for row in matching[(page - 1) * per_page:page * per_page]],
            'counts': cls.count(rows),
            'meta': {'page': page, 'per_page': per_page, 'total': len(matching), 'pages': -(-len(matching) // per_page)},
        }

    @staticmethod
    def _serialize(row: DryingRow) -> dict:
        cow = row.cow
        return {
            'id': cow.id, 'name': cow.name, 'tag_number': cow.tag_number,
            'milking_status': MilkingStatusService.compute(cow),
            'drying': row.drying.as_dict(),
            'question': row.question,
            'last_milk_date': row.last_milk_date.isoformat() if row.last_milk_date else None,
        }
