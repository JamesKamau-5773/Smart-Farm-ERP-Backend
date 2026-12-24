"""Owner of one question: a cow counted as milked may have dried by herself, or her milk was not recorded.

The system only asks. A person answers: DryOffService when she is dry, ``answer_still_milking`` when not.
* ``suspected_dry``: each of her last recorded days, all since her last calving, was very low.
* ``missing_records``: no record for several whole days while other cows had one on each of them. It
  means "did you forget to record?", never "she is dry".
A cow gets one question at most: low records say more than missing ones, so suspected_dry comes first.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Optional

from app import db
from app.models.drying import StillMilkingAnswer
from app.models.livestock import Cow, CowStatus
from app.repositories.drying_repo import DryingQuestionRepository
from app.services.drying_rules import (
    LOW_MILK_DAYS, LOW_MILK_LITRES, MISSING_RECORD_DAYS, STILL_MILKING_HIDES_DAYS,
)
from app.services.milking_status_service import MilkingStatusService
from app.utils.clock import farm_day_bounds, farm_today, to_farm_date

SUSPECTED_DRY, MISSING_RECORDS = 'suspected_dry', 'missing_records'


@dataclass(frozen=True)
class MilkRecordFacts:
    question: Optional[str]
    last_milk_date: Optional[date]


class DryingQuestionService:
    @classmethod
    def for_cows(cls, tenant_id: int, cows: Iterable[Cow], today: Optional[date] = None) -> dict[int, MilkRecordFacts]:
        """``cows``: the farm's cows in milk."""
        today, cows = today or farm_today(), list(cows)
        if not cows:
            return {}
        recorded = DryingQuestionRepository.last_recorded_days(tenant_id, [cow.id for cow in cows], LOW_MILK_DAYS)
        missing_from = today - timedelta(days=MISSING_RECORD_DAYS)
        milked_days = DryingQuestionRepository.days_with_milk(tenant_id, missing_from, today - timedelta(days=1))
        farm_recorded_daily = len(milked_days) == MISSING_RECORD_DAYS
        answered = DryingQuestionRepository.answers_since(tenant_id, cls._hidden_since(today))
        facts = {}
        for cow in cows:
            days = recorded.get(cow.id, [])
            question = None
            if cow.id not in answered:
                if cls._all_low(cow, days):
                    question = SUSPECTED_DRY
                elif farm_recorded_daily and cls._is_missing(cow, days, missing_from):
                    question = MISSING_RECORDS
            facts[cow.id] = MilkRecordFacts(question, days[0][0] if days else None)
        return facts

    @classmethod
    def on_farm(cls, tenant_id: int) -> dict[int, str]:
        """The cows in question and which question, for a list: a fixed number of queries."""
        facts = cls.for_cows(tenant_id, MilkingStatusService.in_milk_on_farm(tenant_id))
        return {cow_id: fact.question for cow_id, fact in facts.items() if fact.question}

    @classmethod
    def for_cow(cls, cow: Cow) -> Optional[str]:
        """What the farm's list asks about this one cow."""
        if not cow.in_herd or MilkingStatusService.compute(cow) != CowStatus.LACTATING:
            return None
        return cls.for_cows(cow.tenant_id, [cow])[cow.id].question

    @classmethod
    def is_suspected_dry(cls, cow: Cow) -> bool:
        """The same question for one cow, so a milk drop alert does not ask about her a second time."""
        if MilkingStatusService.compute(cow) != CowStatus.LACTATING:
            return False
        if DryingQuestionRepository.answers_since(cow.tenant_id, cls._hidden_since(farm_today()), cow.id):
            return False
        days = DryingQuestionRepository.last_recorded_days(cow.tenant_id, [cow.id], LOW_MILK_DAYS)
        return cls._all_low(cow, days.get(cow.id, []))

    @classmethod
    def answer_still_milking(cls, cow: Cow, user_id: Optional[int]) -> StillMilkingAnswer:
        """She is still milked. An answer that still hides the question stands. The caller commits."""
        standing = DryingQuestionRepository.answers_since(cow.tenant_id, cls._hidden_since(farm_today()), cow.id)
        if cow.id in standing:
            return standing[cow.id]
        answer = StillMilkingAnswer(tenant_id=cow.tenant_id, cow_id=cow.id, answered_by=user_id)
        db.session.add(answer)
        return answer

    @staticmethod
    def hidden_until(answer: StillMilkingAnswer) -> date:
        """The first day the question may be asked again."""
        return to_farm_date(answer.answered_at) + timedelta(days=STILL_MILKING_HIDES_DAYS)

    @staticmethod
    def _hidden_since(today: date):
        return farm_day_bounds(today - timedelta(days=STILL_MILKING_HIDES_DAYS - 1))[0]

    @staticmethod
    def _all_low(cow: Cow, days: list) -> bool:
        calved = MilkingStatusService.last_calving_date(cow)
        return len(days) == LOW_MILK_DAYS and all(
            litres <= LOW_MILK_LITRES and (calved is None or day >= calved) for day, litres in days)

    @staticmethod
    def _is_missing(cow: Cow, days: list, missing_from: date) -> bool:
        """Not a cow that calved, or was added, during those days: nobody could have recorded her."""
        in_milk_since = max(filter(None, (MilkingStatusService.last_calving_date(cow), to_farm_date(cow.created_at))),
                            default=None)
        if in_milk_since is not None and in_milk_since > missing_from:
            return False
        return not days or days[0][0] < missing_from
