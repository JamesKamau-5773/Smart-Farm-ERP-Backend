"""A person says what is true of a cow in milk: she is dried, or she is still milked.

It orders the owners of each fact in one transaction: MilkingStatusService dries her (and ends the
reminder), AnimalTimelineService keeps who confirmed it and when.
"""
from __future__ import annotations

from typing import Optional

from app import db
from app.models.drying import StillMilkingAnswer
from app.models.livestock import AnimalTimelineEvent, Cow, CowStatus
from app.repositories.cow_repo import CowRepository
from app.repositories.supply_repo import MilkRepository
from app.services.animal_timeline_service import AnimalTimelineService
from app.services.breeding_status_service import BreedingStatusService
from app.services.drying_question_service import DryingQuestionService
from app.services.milking_status_service import MilkingStatusService
from app.services.timeline_categories import DRY_OFF
from app.utils.api_errors import ApiError, ErrorCode

REASONS = ('planned', 'natural', 'illness', 'other')


class DryOffService:
    @classmethod
    def confirm(cls, tenant_id: int, cow_id: int, data: dict, user_id: Optional[int]) -> tuple[Cow, AnimalTimelineEvent]:
        reason, notes = cls._parse_reason(data.get('reason')), cls._parse_notes(data.get('notes'))
        cow = cls._lock_lactating(tenant_id, cow_id)
        day = MilkingStatusService.resolve_dry_date(cow, data.get('dry_date'))
        milk_days = MilkRepository.recorded_days_from(cow.id, tenant_id, day)
        if milk_days:
            raise ApiError(
                ErrorCode.MILK_AFTER_DRY_DATE,
                f'Milk is recorded for {cow.name or cow.tag_number} on or after {day.isoformat()}. '
                'Choose a later date, or correct those records first.',
                details={'cow_id': cow.id, 'dry_date': day.isoformat(),
                         'milk_dates': [milk_day.isoformat() for milk_day in milk_days]})
        calving = BreedingStatusService.expected_calving_date(cow)
        MilkingStatusService.change(cow, CowStatus.DRY, day.isoformat())
        event = AnimalTimelineService.add_event(
            tenant_id=tenant_id, cow_id=cow.id, event_type=DRY_OFF, title='Dried off', description=notes,
            event_date=day, created_by=user_id,
            event_data={'dry_date': day.isoformat(), 'reason': reason, 'notes': notes,
                        'expected_calving_date': calving.isoformat() if calving else None})
        db.session.commit()
        return cow, event

    @classmethod
    def still_milking(cls, tenant_id: int, cow_id: int, user_id: Optional[int]) -> StillMilkingAnswer:
        answer = DryingQuestionService.answer_still_milking(cls._lock_lactating(tenant_id, cow_id), user_id)
        db.session.commit()
        return answer

    @staticmethod
    def _lock_lactating(tenant_id: int, cow_id: int) -> Cow:
        """Held until the commit: milk being recorded for her, or a second tap, waits its turn."""
        cow = CowRepository.lock(cow_id, tenant_id)
        if cow is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Animal not found.', 404)
        status = MilkingStatusService.compute(cow)
        if not cow.in_herd or status != CowStatus.LACTATING:
            raise ApiError(ErrorCode.COW_NOT_LACTATING, 'Only a cow in the herd that is Lactating can be confirmed here.',
                           details={'cow_id': cow.id, 'milking_status': status})
        return cow

    @staticmethod
    def _parse_reason(raw) -> str:
        if raw in (None, ''):
            why = 'required'
        elif raw in REASONS:
            return raw
        else:
            why = 'invalid'
        raise ApiError(ErrorCode.VALIDATION_ERROR, f"reason must be one of {', '.join(REASONS)}.", 400,
                       fields={'reason': why})

    @staticmethod
    def _parse_notes(raw) -> Optional[str]:
        if raw is not None and not isinstance(raw, str):
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'notes must be text.', 400, fields={'notes': 'invalid'})
        return (raw or '').strip() or None
