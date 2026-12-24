"""Takes back a calving recorded by mistake, completely or not at all.

The owners of each fact put their own part back; this service only orders them in one transaction.
Nothing is deleted: the event stays and is marked undone, its lactation cycle no longer counts, and
its calves are archived like any other animal.
"""
from __future__ import annotations

from typing import Optional

from app import db
from app.models.calving import CalvingRecord
from app.repositories.calving_repo import CalvingRepository
from app.repositories.cow_repo import CowRepository
from app.repositories.lactation_cycle_repo import LactationCycleRepository
from app.services.animal_archive_service import AnimalArchiveService
from app.services.breeding_reminder_service import BreedingReminderService
from app.services.calving_facts import Calving
from app.services.calving_undo_rules import blocked_by
from app.services.insemination_outcome_service import PENDING, InseminationOutcomeService
from app.services.milking_status_service import MilkingStatusService
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import utc_now

MAX_REASON = 200


class CalvingUndoService:
    @classmethod
    def undo(cls, tenant_id: int, mother_id: int, calving_id: int, data: dict, user_id: Optional[int]) -> Calving:
        reason = cls._parse_reason(data.get('reason'))
        try:
            calving = cls._locked(tenant_id, mother_id, calving_id)
            cls._refuse_if_blocked(calving)
            chosen = cls._chosen_milking_status(calving, data)
            cls._refuse_if_blocked(calving, chosen)
            cls._reverse(calving, chosen, data.get('dry_date'))
            cls._mark_undone(calving, reason, user_id)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        if calving.insemination is not None and calving.insemination.status == PENDING:
            # Its check reminders were skipped while it counted as Calved. Each is sent once at most.
            BreedingReminderService.schedule(calving.insemination)
        return Calving.load(calving.event, calving.mother)

    @staticmethod
    def _parse_reason(raw) -> str:
        def refuse(message: str, why: str):
            raise ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields={'reason': why})

        if raw is not None and not isinstance(raw, str):
            refuse('reason must be text.', 'invalid')
        reason = (raw or '').strip()
        if not reason:
            refuse('Say why this calving is being undone.', 'required')
        if len(reason) > MAX_REASON:
            refuse(f'reason can have at most {MAX_REASON} characters.', 'too_long')
        return reason

    @staticmethod
    def _locked(tenant_id: int, mother_id: int, calving_id: int) -> Calving:
        """The calving, with the mother and calves held: a second undo waits here, then sees the first."""
        mother = CowRepository.lock(mother_id, tenant_id)
        event = CalvingRepository.get_event(calving_id, mother_id, tenant_id) if mother else None
        if event is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Calving not found for this animal.', 404)
        calving = Calving.load(event, mother)
        if calving.is_undone:
            raise ApiError(ErrorCode.CONFLICT, 'This calving has already been undone.', 409)
        for calf in calving.calves:
            CowRepository.lock(calf.id, tenant_id)
        return calving

    @staticmethod
    def _refuse_if_blocked(calving: Calving, chosen: Optional[str] = None) -> None:
        codes = blocked_by(calving, chosen)
        if codes:
            raise ApiError(ErrorCode.CALVING_UNDO_BLOCKED, 'This calving cannot be undone: other records depend on it.',
                           409, details={'blocked_by': codes})

    @staticmethod
    def _chosen_milking_status(calving: Calving, data: dict) -> Optional[str]:
        """Only when her earlier status was never saved; otherwise the saved one is restored."""
        if not calving.needs_milking_status:
            return None
        if data.get('milking_status') in (None, ''):
            raise ApiError(ErrorCode.VALIDATION_ERROR,
                           'Her milking status before this calving was not saved. Send milking_status.', 400,
                           fields={'milking_status': 'required'})
        return MilkingStatusService.parse(data['milking_status'])

    @staticmethod
    def _reverse(calving: Calving, chosen: Optional[str], dry_date) -> None:
        mother, saved = calving.mother, calving.saved_state
        InseminationOutcomeService.undo_calving(mother, calving.insemination, saved)
        cycle = LactationCycleRepository.of_calving(mother.id, calving.day, calving.record)
        if saved is not None:
            MilkingStatusService.restore_before_calving(mother, cycle, saved)
        else:
            MilkingStatusService.set_before_calving(mother, cycle, calving.day, chosen, dry_date)
        for calf in calving.calves:
            AnimalArchiveService.archive(calf)

    @staticmethod
    def _mark_undone(calving: Calving, reason: str, user_id: Optional[int]) -> None:
        record = calving.record
        if record is None:
            record = CalvingRecord(tenant_id=calving.event.tenant_id, event_id=calving.event.id, state_saved=False)
            db.session.add(record)
        record.calf_ids = [calf.id for calf in calving.calves]
        record.undone_at, record.undone_by, record.undo_reason = utc_now(), user_id, reason
