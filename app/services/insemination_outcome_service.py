"""The one place an insemination's outcome changes, and the cow with it.

Outcomes are the breeding log's existing values: Pending (awaiting the check), Pregnant
(confirmed), Failed (unsuccessful) and Calved. An insemination stays confirmed only while the
pregnancy it started lasts: if that ends without a calving it becomes Failed. Calved is final while
the calving is recorded: undo the calving instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

from app.models.calving import CalvingRecord
from app.models.livestock import BreedingLog, Cow
from app.repositories.breeding_repo import BreedingLogRepository
from app.repositories.calving_repo import CalvingRepository
from app.services.animal_timeline_service import AnimalTimelineService
from app.services.breeding_status_service import BreedingStatusService
from app.services.calving_facts import calving_data, calving_day
from app.services.milking_status_service import MilkingStatusService
from app.services.reproduction_service import ReproductionService
from app.services.timeline_categories import BREEDING_STATUS_UPDATE
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_today

PENDING = 'Pending'
CONFIRMED = 'Pregnant'
UNSUCCESSFUL = 'Failed'
CALVED = 'Calved'
CHECK_RESULTS = (CONFIRMED, UNSUCCESSFUL)
CONFIRMATION_METHODS = ('ultrasound', 'palpation', 'lab_test', 'no_return_to_heat', 'other')


@dataclass(frozen=True)
class Check:
    """What the person recorded about a pregnancy check; None for what they left out."""
    day: Optional[date] = None
    method: Optional[str] = None

    @property
    def is_given(self) -> bool:
        return self.day is not None or self.method is not None

    @classmethod
    def from_request(cls, data: dict) -> 'Check':
        method = data.get('confirmation_method') or None
        if method is not None and method not in CONFIRMATION_METHODS:
            raise ApiError(ErrorCode.VALIDATION_ERROR,
                           f"confirmation_method must be one of {', '.join(CONFIRMATION_METHODS)}.",
                           400, fields={'confirmation_method': 'invalid'})
        day = None
        if data.get('check_date') not in (None, ''):
            try:
                day = date.fromisoformat(str(data['check_date']))
            except ValueError:
                raise ApiError(ErrorCode.VALIDATION_ERROR, 'check_date must be in YYYY-MM-DD format.', 400,
                               fields={'check_date': 'invalid'})
            if day > farm_today():
                raise ApiError(ErrorCode.VALIDATION_ERROR, 'check_date cannot be in the future.', 400,
                               fields={'check_date': 'in_future'})
        return cls(day=day, method=method)

    def require_possible_for(self, log: BreedingLog) -> None:
        """Refuses a result dated before the insemination it is about. With no day given, it is today's."""
        if not ReproductionService.result_possible_on(log.insemination_date, self.day or farm_today()):
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'check_date cannot be before the insemination.', 400,
                           fields={'check_date': 'before_insemination'})


@dataclass(frozen=True)
class Ended:
    """An insemination that became unsuccessful because of another record, and the day it did."""
    log: BreedingLog
    day: Optional[date]
    reason: str


@dataclass(frozen=True)
class Outcome:
    """A change that was applied, ready to be put on the timeline once it is committed."""
    cow: Cow
    status: str
    log: Optional[BreedingLog]
    check: Check
    ended: tuple[Ended, ...] = ()
    changed: bool = True  # False: it was already set. Only details of its check may be added.


class InseminationOutcomeService:
    @classmethod
    def register(cls, log: BreedingLog, cow: Cow) -> list[Ended]:
        """A new insemination: it replaces the ones still pending, and ends a recorded pregnancy
        (she is served again). One dated before a later insemination is history: unsuccessful.
        Returns the inseminations that became unsuccessful, for ``announce_ended``."""
        latest, *earlier = BreedingLogRepository.list_by_cow(cow.id, cow.tenant_id)
        ended = []
        for previous in earlier:
            if previous.status == PENDING:
                previous.status = UNSUCCESSFUL
                ended.append(Ended(previous, previous.insemination_date, 'Superseded by a later insemination'))
        if log is latest:
            ended += cls._end_pregnancy(cow, log.insemination_date, 'Inseminated again without a calving', keep=log)
        return ended

    @staticmethod
    def announce_ended(ended: Iterable[Ended]) -> None:
        for change in ended:
            AnimalTimelineService.record_event(
                tenant_id=change.log.tenant_id, cow_id=change.log.cow_id, event_type=BREEDING_STATUS_UPDATE,
                title='Insemination unsuccessful', description=f'{change.reason}.', event_date=change.day,
                event_data={'breeding_log_id': change.log.id, 'status': UNSUCCESSFUL, 'reason': change.reason},
            )

    @classmethod
    def apply(cls, cow: Cow, log: BreedingLog, status: str, check: Check) -> Outcome:
        """An outcome recorded on one insemination. The caller commits, then calls ``announce``.

        On an insemination older than the one that made her pregnant, it corrects history only:
        the cow's own statuses belong to the later one."""
        if status in CHECK_RESULTS:
            check.require_possible_for(log)
        if log.status == CALVED and status != CALVED:
            cls._take_back_calved(cow, log, status)
        if log.status == status:
            return Outcome(cow, status, log, check, changed=False)
        ended = []
        is_history = any(cls._order(other) > cls._order(log) for other in cls._confirmed(cow))
        log.status = status
        if status == CONFIRMED:
            BreedingStatusService.mark_pregnant(cow, log.expected_calving_date)
        elif is_history:
            pass
        elif status == CALVED:
            BreedingStatusService.end_pregnancy(cow)
            MilkingStatusService.mark_calved(cow)
        else:
            ended = cls._end_pregnancy(cow, check.day, 'The pregnancy ended without a calving', keep=log)
        return Outcome(cow, status, log, check, tuple(ended))

    @classmethod
    def _take_back_calved(cls, cow: Cow, log: BreedingLog, status: str) -> None:
        """Marked Calved by mistake. Refused while it would contradict another record."""
        later = [other for other in BreedingLogRepository.list_by_cow(cow.id, cow.tenant_id)
                 if cls._order(other) > cls._order(log)]
        problem = None
        if cls._has_calving(cow, log, later):
            problem = 'A calving is recorded for this insemination. Undo the calving instead.'
        elif status == PENDING:
            problem = 'An insemination marked Calved can be corrected to Pregnant or Failed only.'
        elif status == CONFIRMED and later:
            problem = 'She was inseminated again since, so this insemination can be corrected to Failed only.'
        if problem:
            raise ApiError(ErrorCode.CONFLICT, problem, 409)
        marked_on = AnimalTimelineService.day_outcome_was_recorded(
            tenant_id=cow.tenant_id, cow_id=cow.id, event_type=BREEDING_STATUS_UPDATE,
            breeding_log_id=log.id, status=CALVED)
        if marked_on is not None:
            MilkingStatusService.unmark_calved(cow, marked_on)

    @staticmethod
    def _has_calving(cow: Cow, log: BreedingLog, later: list[BreedingLog]) -> bool:
        """Saved with it, or saved with no insemination (hers was already marked Calved) while this was
        her latest one."""
        for event in CalvingRepository.counted(cow.id, cow.tenant_id):
            linked, day = calving_data(event).get('breeding_log_id'), calving_day(event)
            if linked == log.id:
                return True
            if linked is None and day >= log.insemination_date and not any(
                    other.insemination_date <= day for other in later):
                return True
        return False

    @classmethod
    def undo_calving(cls, cow: Cow, log: Optional[BreedingLog], saved: Optional[CalvingRecord]) -> None:
        """The calving did not happen: its insemination and her pregnancy as they were before it. Without a
        saved state the insemination was confirmed, which is what made her calve."""
        reopened = log is not None and log.status == CALVED
        if reopened:
            log.status = (saved and saved.insemination_outcome) or CONFIRMED
        if saved is not None:
            BreedingStatusService.restore_before_calving(cow, saved)
        elif reopened:
            BreedingStatusService.mark_pregnant(cow, log.expected_calving_date)

    @staticmethod
    def correct_history(log: BreedingLog, status: str) -> None:
        """Repairs the outcome of a past insemination, whatever it was. The cow's own statuses stay: they
        come from what happened to her since."""
        log.status = status

    @classmethod
    def apply_check(cls, cow: Cow, *, pregnant: bool, check: Check, due_date: Optional[date] = None) -> Outcome:
        """A check recorded on the cow. Positive: linked to her latest insemination still pending on
        that day, or to none. Negative: the same, or else the one that was confirmed; nothing stays
        confirmed. The caller commits, then calls ``announce``."""
        log = BreedingLogRepository.latest_pending_on(cow.id, cow.tenant_id, check.day or farm_today())
        if pregnant:
            if log is None:
                BreedingStatusService.mark_pregnant(cow, due_date)
                return Outcome(cow, CONFIRMED, None, check)
            outcome = cls.apply(cow, log, CONFIRMED, check)
            if due_date is not None:
                cow.due_date = due_date
            return outcome
        log = log or next(iter(cls._confirmed(cow)), None)
        if log is not None:
            check.require_possible_for(log)
            log.status = UNSUCCESSFUL
        ended = cls._end_pregnancy(cow, check.day, 'The pregnancy ended without a calving', keep=log)
        return Outcome(cow, UNSUCCESSFUL if log else BreedingStatusService.OPEN, log, check, tuple(ended))

    @classmethod
    def add_check_details(cls, cow: Cow, check: Check) -> Outcome:
        """Details of the check that already made her pregnant. The caller calls ``announce``."""
        log = next(iter(cls._confirmed(cow)), None)
        if log is not None:
            check.require_possible_for(log)
        return Outcome(cow, CONFIRMED, log, check, changed=False)

    @staticmethod
    def _order(log: BreedingLog) -> tuple:
        return log.insemination_date, log.id

    @staticmethod
    def _confirmed(cow: Cow) -> list[BreedingLog]:
        """Her confirmed inseminations, latest first."""
        return [log for log in BreedingLogRepository.list_by_cow(cow.id, cow.tenant_id) if log.status == CONFIRMED]

    @classmethod
    def _end_pregnancy(cls, cow: Cow, day: Optional[date], reason: str, keep: Optional[BreedingLog]) -> list[Ended]:
        """Not pregnant any more and no calving: no insemination but ``keep`` stays confirmed."""
        BreedingStatusService.end_pregnancy(cow)
        ended = [Ended(log, day, reason) for log in cls._confirmed(cow) if log is not keep]
        for change in ended:
            change.log.status = UNSUCCESSFUL
        return ended

    @classmethod
    def announce(cls, outcome: Outcome, user_id=None) -> None:
        if not outcome.changed:
            adds_details = outcome.check.is_given and outcome.status in CHECK_RESULTS
            if not adds_details or cls._update_announced_check(outcome):
                return
        cow, log = outcome.cow, outcome.log
        due_date = cow.due_date if outcome.status == CONFIRMED else None
        AnimalTimelineService.record_event(
            tenant_id=cow.tenant_id, cow_id=cow.id, event_type=BREEDING_STATUS_UPDATE,
            title=f'Breeding status changed to {outcome.status}',
            event_date=outcome.check.day,
            event_data={
                'breeding_log_id': log.id if log else None,
                'status': outcome.status,
                'expected_calving_date': due_date.isoformat() if due_date else None,
                'confirmation_method': outcome.check.method,
            },
            created_by=user_id,
        )
        cls.announce_ended(outcome.ended)

    @staticmethod
    def _update_announced_check(outcome: Outcome) -> bool:
        """Puts new check details on the event that announced this outcome. False when there is none:
        an older version or the repair script set the outcome without an event."""
        changes = {'confirmation_method': outcome.check.method} if outcome.check.method else {}
        return AnimalTimelineService.update_outcome_event(
            tenant_id=outcome.cow.tenant_id, cow_id=outcome.cow.id, event_type=BREEDING_STATUS_UPDATE,
            breeding_log_id=outcome.log.id if outcome.log else None, status=outcome.status,
            event_date=outcome.check.day, event_data=changes)
