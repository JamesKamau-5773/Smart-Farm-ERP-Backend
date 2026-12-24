"""Owner of one fact: when a cow in milk should be dried, and how near that day is.

It applies only to a cow in the herd that is Lactating and Pregnant. Nothing here is stored but her own
planned date: the rest is worked out when asked, so a new farm setting moves every cow still in milk.
It never changes a milking status: she counts as milked until a person confirms she is dried
(DryOffService, or the edit form).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from app.models.livestock import Cow, CowStatus
from app.services.breeding_status_service import BreedingStatusService
from app.services.drying_rules import UPCOMING_DAYS
from app.services.farm_settings_service import FarmSettingsService
from app.services.milking_status_service import MilkingStatusService
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_today

NONE, UPCOMING, DUE, OVERDUE, NO_CALVING_DATE = 'none', 'upcoming', 'due', 'overdue', 'no_calving_date'
OWN_DATE, FARM_SETTING = 'cow', 'farm'


@dataclass(frozen=True)
class Drying:
    state: str = NONE
    due_date: Optional[date] = None
    source: Optional[str] = None
    days_left: Optional[int] = None  # negative once overdue
    expected_calving_date: Optional[date] = None

    def as_dict(self) -> dict:
        return {
            'due_date': self.due_date.isoformat() if self.due_date else None,
            'source': self.source,
            'state': self.state,
            'days_left': self.days_left,
            'expected_calving_date': self.expected_calving_date.isoformat() if self.expected_calving_date else None,
        }


class DryingScheduleService:
    @staticmethod
    def applies_to(cow: Cow) -> bool:
        return (cow.in_herd and BreedingStatusService.is_marked_pregnant(cow)
                and MilkingStatusService.compute(cow) == CowStatus.LACTATING)

    @classmethod
    def compute(cls, cow: Cow, *, today: Optional[date] = None, farm_days: Optional[int] = None) -> Drying:
        """``farm_days``: the farm's setting when the caller already has it (lists), to ask for it once."""
        if not cls.applies_to(cow):
            return Drying()
        calving = BreedingStatusService.expected_calving_date(cow)
        if cow.planned_dry_date is not None:
            due, source = cow.planned_dry_date, OWN_DATE
        elif calving is not None:
            days = FarmSettingsService.days_to_dry(cow.tenant_id) if farm_days is None else farm_days
            due, source = calving - timedelta(days=days), FARM_SETTING
        else:
            return Drying(state=NO_CALVING_DATE)
        days_left = (due - (today or farm_today())).days
        return Drying(cls._state(days_left), due, source, days_left, calving)

    @staticmethod
    def _state(days_left: int) -> str:
        if days_left < 0:
            return OVERDUE
        if days_left == 0:
            return DUE
        return UPCOMING if days_left <= UPCOMING_DAYS else NONE

    # Her own planned date. The caller commits.

    @classmethod
    def plan(cls, cow: Cow, raw) -> None:
        """Sets her own date for this pregnancy; None or empty goes back to the farm's setting."""
        if raw in (None, ''):
            cow.planned_dry_date = None
            return
        if not cls.applies_to(cow):
            cls._refuse('A date to dry can only be planned for a cow that is Lactating and Pregnant.',
                        'not_milking_and_pregnant')
        try:
            day = date.fromisoformat(str(raw))
        except ValueError:
            cls._refuse('planned_dry_date must be in YYYY-MM-DD format.', 'invalid')
        calved = MilkingStatusService.last_calving_date(cow)
        if calved is not None and day < calved:
            cls._refuse(f'planned_dry_date cannot be before her last calving ({calved.isoformat()}).',
                        'before_last_calving')
        cow.planned_dry_date = day

    @classmethod
    def check_plan(cls, cow: Cow) -> None:
        """Her own date must stay before the expected calving, whichever of the two was changed."""
        calving = BreedingStatusService.expected_calving_date(cow)
        if cow.planned_dry_date is not None and calving is not None and cow.planned_dry_date >= calving:
            cls._refuse(f'planned_dry_date must be before her expected calving ({calving.isoformat()}).',
                        'not_before_calving')

    @staticmethod
    def _refuse(message: str, reason: str) -> None:
        raise ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields={'planned_dry_date': reason})
