from __future__ import annotations

from typing import TYPE_CHECKING

from app.models.livestock import CowStatus
from app.utils.clock import farm_today
if TYPE_CHECKING:
    from app.models.livestock import Cow
from app.repositories.breeding_repo import BreedingLogRepository
from app.services.breeding_status_service import BreedingStatusService
from app.services.drying_question_service import DryingQuestionService
from app.services.drying_schedule_service import DryingScheduleService
from app.services.milking_status_service import MilkingStatusService


class CowStatusService:
    """Puts an animal's display fields together, so every consumer (herd list, animal passport,
    PDF export) reports the same backend-owned truth.

    The two statuses belong to their owners: MilkingStatusService and BreedingStatusService.
    ``current_status`` is the deprecated combination of both (Pregnant hides the milking status).
    """

    @staticmethod
    def compute_current_status(cow: "Cow") -> str | None:
        """Deprecated combined status, kept as it was while the frontend still reads it."""
        if BreedingStatusService.is_marked_pregnant(cow):
            return BreedingStatusService.PREGNANT
        return MilkingStatusService.lifecycle(cow)

    @staticmethod
    def compute_days_since_calving(cow) -> int | None:
        """From her last calving to the farm's today; None when there is none or its day is not known."""
        calved = MilkingStatusService.last_calving_date(cow)
        return max((farm_today() - calved).days, 0) if calved is not None else None

    @staticmethod
    def compute_days_in_milk(cow) -> int | None:
        if MilkingStatusService.compute(cow) != CowStatus.LACTATING:
            return None
        return CowStatusService.compute_days_since_calving(cow)

    @staticmethod
    def compute_days_open(cow, tenant_id: int) -> int | None:
        """From her last calving to the insemination that made her pregnant, or to today while she is not.

        An insemination before that calving led to it or to an earlier one, so it never counts. None
        when she is pregnant from an insemination nobody recorded: its day is not known.
        """
        if not BreedingStatusService.is_marked_pregnant(cow):
            return CowStatusService.compute_days_since_calving(cow)
        calved = MilkingStatusService.last_calving_date(cow)
        confirmed = BreedingLogRepository.get_active_pregnancy_for_cow(cow.id, tenant_id)
        if calved is None or confirmed is None or confirmed.insemination_date < calved:
            return None
        return (confirmed.insemination_date - calved).days

    @staticmethod
    def compute_status_fields(cow, tenant_id: int, *, drying_questions: dict[int, str] | None = None) -> dict:
        """``drying_questions``: the farm's (DryingQuestionService.on_farm) when the caller lists cows, to ask once."""
        breeding_status = BreedingStatusService.compute(cow, tenant_id)
        dry_date = MilkingStatusService.dry_date(cow)
        calved = MilkingStatusService.last_calving_date(cow)
        last_calving = calved.isoformat() if calved else None
        return {
            "milking_status": MilkingStatusService.compute(cow),
            "breeding_status": breeding_status,
            "dry_date": dry_date.isoformat() if dry_date else None,
            "has_calved": MilkingStatusService.has_calved(cow),
            "last_calving_date": last_calving,
            "last_calved": last_calving,  # deprecated copies of last_calving_date
            "lastCalved": last_calving,
            "current_status": CowStatusService.compute_current_status(cow),  # deprecated
            "pregnancy_status": breeding_status,  # deprecated name of breeding_status
            "days_since_calving": CowStatusService.compute_days_since_calving(cow),
            "days_in_milk": CowStatusService.compute_days_in_milk(cow),
            "days_open": CowStatusService.compute_days_open(cow, tenant_id),
            "drying": DryingScheduleService.compute(cow).as_dict(),
            "drying_question": (DryingQuestionService.for_cow(cow) if drying_questions is None
                                else drying_questions.get(cow.id)),
        }
