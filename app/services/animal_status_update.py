"""The status fields of an added animal (POST) or an update (PATCH), handed to the owner of each fact."""
from __future__ import annotations

from typing import Optional

from app.models.livestock import Cow, CowStatus
from app.services.breeding_status_service import BreedingStatusService
from app.services.cow_status_service import CowStatusService
from app.services.drying_schedule_service import DryingScheduleService
from app.services.insemination_outcome_service import Check, InseminationOutcomeService, Outcome
from app.services.milking_status_service import MilkingStatusService
from app.utils.api_errors import ApiError, ErrorCode


def apply_new_animal_fields(cow: Cow, data: dict) -> None:
    MilkingStatusService.set_for_new_cow(
        cow, milking_status=data.get('milking_status'), combined_status=data.get('current_status'),
        dry_date=data.get('dry_date'), has_calved=data.get('has_calved'),
        last_calving_date=data.get('last_calving_date'),
    )


def _clears_dry_date(cow: Cow, data: dict) -> bool:
    """``dry_date: null`` for a cow who is Dry and stays so. For any other cow null says nothing."""
    return ('dry_date' in data and data['dry_date'] is None
            and MilkingStatusService.compute(cow) == CowStatus.DRY
            and data.get('milking_status', CowStatus.DRY) == CowStatus.DRY)


def apply_milking_fields(cow: Cow, data: dict) -> None:
    if _clears_dry_date(cow, data):
        MilkingStatusService.clear_dry_date(cow)
    if 'milking_status' in data:
        MilkingStatusService.change(cow, data['milking_status'], data.get('dry_date'))
    elif data.get('dry_date') not in (None, ''):
        MilkingStatusService.change(cow, MilkingStatusService.compute(cow), data['dry_date'])
    elif 'current_status' in data and data['current_status'] != CowStatusService.compute_current_status(cow):
        # Deprecated combined field. Current forms send it back unchanged with every edit, so only a
        # value that differs from what she shows is a change.
        MilkingStatusService.change_from_combined(cow, data['current_status'])


def apply_breeding_fields(cow: Cow, data: dict) -> Optional[Outcome]:
    """Open and Pregnant are check results; served comes only from recording an insemination."""
    field = next((name for name in ('breeding_status', 'pregnancy_status') if name in data), None)
    if field is None:
        return None
    wanted, current = data[field], BreedingStatusService.compute(cow, cow.tenant_id)
    if wanted == current:
        check = Check.from_request(data)
        if wanted == BreedingStatusService.PREGNANT and check.is_given:
            return InseminationOutcomeService.add_check_details(cow, check)
        return None
    if wanted not in (BreedingStatusService.OPEN, BreedingStatusService.PREGNANT):
        raise ApiError(ErrorCode.VALIDATION_ERROR,
                       f'{field} can be set to Open or Pregnant. Record an insemination to mark her served.', 400,
                       fields={field: 'invalid'})
    return InseminationOutcomeService.apply_check(
        cow, pregnant=wanted == BreedingStatusService.PREGNANT, check=Check.from_request(data),
        due_date=cow.due_date if data.get('due_date') else None,
    )


def apply_drying_fields(cow: Cow, data: dict) -> None:
    """Her own date to dry. Last of all: it depends on both statuses and the expected calving."""
    if not cow.in_herd:
        cow.planned_dry_date = None
    if 'planned_dry_date' in data:
        DryingScheduleService.plan(cow, data['planned_dry_date'])
    DryingScheduleService.check_plan(cow)
