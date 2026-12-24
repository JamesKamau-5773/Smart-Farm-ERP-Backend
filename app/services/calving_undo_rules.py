"""What stops a calving from being undone. Each rule answers for one ``blocked_by`` code."""
from __future__ import annotations

from typing import Optional

from app.models.livestock import CowStatus
from app.repositories.animal_record_repo import have_records
from app.repositories.breeding_repo import BreedingLogRepository, HeatObservationRepository
from app.repositories.calving_repo import CalvingRepository
from app.repositories.supply_repo import MilkRepository
from app.services.breeding_status_service import BreedingStatusService
from app.services.calving_facts import Calving, calving_day
from app.services.reproduction_service import ReproductionService
from app.utils.clock import to_farm_date

CALF_HAS_RECORDS = 'calf_has_records'
CALF_LEFT_HERD = 'calf_left_herd'
LATER_BREEDING = 'later_breeding'
LATER_MILK = 'later_milk'


def _calf_has_records(calving: Calving) -> bool:
    return have_records([calf.id for calf in calving.calves], calving.mother.tenant_id)


def _calf_left_herd(calving: Calving) -> bool:
    return any(not calf.in_herd for calf in calving.calves)


def _later_breeding(calving: Calving) -> bool:
    # The calving left her open, so a pregnancy now was recorded after it.
    return (BreedingStatusService.is_marked_pregnant(calving.mother) or _later_calving(calving)
            or _later_insemination(calving) or _later_heat(calving))


def _later_calving(calving: Calving) -> bool:
    this = (calving.day, calving.event.id)
    return any((calving_day(other), other.id) > this
               for other in CalvingRepository.counted(calving.mother.id, calving.mother.tenant_id))


def _later_insemination(calving: Calving) -> bool:
    """Done after the calving, or recorded after it: the calving took her latest insemination without
    an outcome, so a later one still open was not there yet."""
    linked = calving.insemination
    is_open = (ReproductionService.OUTCOME_PENDING, BreedingStatusService.PREGNANT)
    return any(
        log.insemination_date > calving.day or (log.status in is_open and (
            linked is None or (log.insemination_date, log.id) > (linked.insemination_date, linked.id)))
        for log in BreedingLogRepository.list_by_cow(calving.mother.id, calving.mother.tenant_id)
        if linked is None or log.id != linked.id
    )


def _later_heat(calving: Calving) -> bool:
    """On a later day, or that same day and recorded after the calving."""
    for heat in HeatObservationRepository.list_by_tenant(calving.mother.tenant_id, calving.mother.id):
        day = to_farm_date(heat.observed_at)
        if day > calving.day or (day == calving.day and heat.created_at > calving.event.created_at):
            return True
    return False


def _later_milk(calving: Calving) -> bool:
    mother = calving.mother
    return bool(MilkRepository.recorded_days_from(mother.id, mother.tenant_id, calving.day))


ALWAYS = ((CALF_HAS_RECORDS, _calf_has_records), (CALF_LEFT_HERD, _calf_left_herd), (LATER_BREEDING, _later_breeding))


def blocked_by(calving: Calving, chosen_status: Optional[str] = None) -> list[str]:
    """``chosen_status``: the milking status given because hers was never saved. Until it is given,
    later milk cannot be judged and is left out."""
    codes = [code for code, applies in ALWAYS if applies(calving)]
    saved = calving.saved_state
    restored = saved.milking_status if saved is not None else chosen_status
    if (saved is not None or chosen_status is not None) and restored != CowStatus.LACTATING and _later_milk(calving):
        codes.append(LATER_MILK)
    return codes
