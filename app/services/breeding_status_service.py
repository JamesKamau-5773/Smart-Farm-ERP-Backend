"""Owner of one fact: is this cow open, served (inseminated, awaiting the check) or pregnant.

Nothing else derives or saves a breeding status. It never touches the milking status.
``cows.pregnancy_status`` holds "Pregnant" while she is confirmed pregnant; served is derived
from her latest insemination still waiting for its outcome.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from dateutil.relativedelta import relativedelta

from app.models.calving import CalvingRecord
from app.models.livestock import Cow
from app.repositories.breeding_repo import BreedingLogRepository
from app.services.reproduction_service import ReproductionService
from app.utils.clock import farm_today


class BreedingStatusService:
    NOT_APPLICABLE = 'Not Applicable'
    OPEN = 'Open'
    SERVED = 'Bred - Pending'
    PREGNANT = 'Pregnant'

    @classmethod
    def is_marked_pregnant(cls, cow: Cow) -> bool:
        return cow.pregnancy_status == cls.PREGNANT

    @classmethod
    def compute(cls, cow: Cow, tenant_id: int) -> str:
        if cow.date_of_birth and relativedelta(farm_today(), cow.date_of_birth).years < 1:
            return cls.NOT_APPLICABLE
        if cls.is_marked_pregnant(cow):
            return cls.PREGNANT
        latest = BreedingLogRepository.get_most_recent_for_cow(cow.id, tenant_id)
        if latest is not None and latest.status == ReproductionService.OUTCOME_PENDING:
            return cls.SERVED
        return cls.OPEN

    @classmethod
    def expected_calving_date(cls, cow: Cow) -> Optional[date]:
        """When this pregnancy ends: her own date, or that of the insemination that was confirmed. None when
        she is not pregnant or nobody knows."""
        if not cls.is_marked_pregnant(cow):
            return None
        if cow.due_date is not None:
            return cow.due_date
        log = BreedingLogRepository.get_active_pregnancy_for_cow(cow.id, cow.tenant_id)
        return log.expected_calving_date if log is not None else None

    # Saving: the caller commits.

    @classmethod
    def mark_pregnant(cls, cow: Cow, due_date: Optional[date]) -> None:
        cow.pregnancy_status = cls.PREGNANT
        cow.due_date = due_date
        cow.planned_dry_date = None  # A date planned for an earlier pregnancy.

    @staticmethod
    def state_before_calving(cow: Cow) -> dict:
        """What a calving is about to end, as a CalvingRecord keeps it."""
        return {'pregnancy_status': cow.pregnancy_status, 'due_date': cow.due_date,
                'planned_dry_date': cow.planned_dry_date}

    @staticmethod
    def restore_before_calving(cow: Cow, saved: CalvingRecord) -> None:
        cow.pregnancy_status, cow.due_date = saved.pregnancy_status, saved.due_date
        cow.planned_dry_date = saved.planned_dry_date

    @classmethod
    def end_pregnancy(cls, cow: Cow) -> None:
        """Not pregnant (any more): open, or served while her latest insemination is pending."""
        cow.pregnancy_status = cls.OPEN
        cow.due_date = cow.planned_dry_date = None
