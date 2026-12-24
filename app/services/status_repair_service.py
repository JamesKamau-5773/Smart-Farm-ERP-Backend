"""Finds animals whose saved statuses contradict their own records, and proposes corrections.

``findings`` only reads. ``apply`` writes the proposals of the cows it is given and nothing else.
A finding whose ``proposed`` is None needs a person's decision and is never applied.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Callable, Iterable, Iterator, Optional

from sqlalchemy import func, or_

from app import db
from app.models.livestock import AnimalTimelineEvent, BreedingLog, Cow, CowStatus
from app.models.supply import MilkLog
from app.repositories.breeding_repo import BreedingLogRepository
from app.repositories.calving_repo import CalvingRepository
from app.repositories.lactation_cycle_repo import LactationCycleRepository
from app.services.breeding_status_service import BreedingStatusService
from app.services.insemination_outcome_service import (
    CALVED, CONFIRMED, PENDING, UNSUCCESSFUL, Check, InseminationOutcomeService,
)
from app.services.milking_status_service import LEGACY_PREGNANT, MilkingStatusService
from app.services.reproduction_service import ReproductionService
from app.services.timeline_categories import BREEDING_STATUS_UPDATE, GENERAL, in_category
from app.utils.clock import farm_today, to_farm_date

# Milk this recent shows she is in milk. Older than that she may be dry: a person decides.
RECENT_MILK_DAYS = 60
# A calving saved without its insemination is matched to one due within this many days of it.
CALVING_MARGIN_DAYS = 21


@dataclass(frozen=True)
class Finding:
    kind: str
    cow_id: int
    tenant_id: int
    cow: str
    current: dict
    proposed: Optional[dict]
    last_milk: Optional[date]
    last_calving: Optional[date]
    reason: str
    write: Optional[Callable[[], None]] = None


class StatusRepairService:
    @classmethod
    def findings(cls, tenant_id: Optional[int] = None, cow_ids: Optional[Iterable[int]] = None) -> list[Finding]:
        cows = Cow.query.filter(Cow.is_active.is_(True))
        if tenant_id is not None:
            cows = cows.filter(Cow.tenant_id == tenant_id)
        if cow_ids is not None:
            cows = cows.filter(Cow.id.in_(list(cow_ids)))
        return [finding for cow in cows.order_by(Cow.tenant_id, Cow.id) for finding in _CowRecords(cow).findings()]

    @classmethod
    def apply(cls, cow_ids: Iterable[int]) -> list[Finding]:
        """Writes the proposals for these cows, all or none. Returns what was written."""
        written = [finding for finding in cls.findings(cow_ids=cow_ids) if finding.write is not None]
        for finding in written:
            finding.write()
        db.session.commit()
        return written


class _CowRecords:
    """One cow with the records her statuses are checked against."""

    def __init__(self, cow: Cow):
        self.cow = cow
        self.saved = {
            'milking_status': cow.status if cow.status == LEGACY_PREGNANT else MilkingStatusService.compute(cow),
            'breeding_status': BreedingStatusService.compute(cow, cow.tenant_id),
        }
        last_milk = db.session.query(func.max(MilkLog.timestamp)).filter(
            MilkLog.cow_id == cow.id, MilkLog.tenant_id == cow.tenant_id).scalar()
        self.last_milk = to_farm_date(last_milk) if last_milk else None
        self.inseminations = BreedingLogRepository.list_by_cow(cow.id, cow.tenant_id)  # latest first
        self.linked_calvings, self.other_calvings = self._calvings()

    def findings(self) -> list[Finding]:
        return [*self._milking(), *self._breeding(), *self._events()]

    def _finding(self, kind: str, proposed: Optional[dict], reason: str, write=None, current=None) -> Finding:
        cow = self.cow
        return Finding(kind=kind, cow_id=cow.id, tenant_id=cow.tenant_id, cow=f'{cow.name or "-"} ({cow.tag_number})',
                       current=current or self.saved, proposed=proposed, last_milk=self.last_milk,
                       last_calving=cow.last_calving_date, reason=reason, write=write if proposed else None)

    # -- Milking status --------------------------------------------------------------------

    def _milking(self) -> Iterable[Finding]:
        saved = self.saved['milking_status']
        if saved == LEGACY_PREGNANT:
            kind, problem = 'pregnant_saved_as_milking_status', '"Pregnant" is saved as her milking status'
        elif saved in (CowStatus.HEIFER, CowStatus.CALF) and self.last_milk is not None:
            kind, problem = 'heifer_with_milk', f'Saved as {saved} but has milk records'
        else:
            return
        status, why = self._milking_status_from_records()
        proposed = {**self.saved, 'milking_status': status} if status else None
        yield self._finding(kind, proposed, f'{problem}; {why}.',
                            lambda: MilkingStatusService.change(self.cow, status))

    def _milking_status_from_records(self) -> tuple[Optional[str], str]:
        if self.last_milk is None:
            return MilkingStatusService.lifecycle(self.cow), 'no milk records, so by her age and calvings'
        days = (farm_today() - self.last_milk).days
        if days <= RECENT_MILK_DAYS:
            return CowStatus.LACTATING, f'last milked {days} days ago'
        return None, f'last milked {days} days ago, so Lactating or Dry: your decision'

    # -- Breeding status -------------------------------------------------------------------

    def _breeding(self) -> Iterable[Finding]:
        yield from self._pregnancy_mark()
        calved = set()
        for log, finding in self._calvings_not_on_inseminations():
            calved.add(log)
            yield finding
        yield from self._earlier_confirmed(calved)

    def _calvings(self) -> tuple[dict[int, date], list[date]]:
        """Her recorded calvings: by the insemination they were saved with, and the other days."""
        events = CalvingRepository.counted(self.cow.id, self.cow.tenant_id)
        linked, days = {}, {self.cow.last_calving_date}
        for event in events:
            day, log_id = to_farm_date(event.event_date), (event.event_data or {}).get('breeding_log_id')
            days.add(day)
            if log_id is not None:
                linked[log_id] = day
        days.update(cycle.actual_calving_date for cycle in LactationCycleRepository.counted(self.cow.id))
        return linked, sorted(days - {None} - set(linked.values()))

    def _calvings_not_on_inseminations(self) -> Iterator[tuple[BreedingLog, Finding]]:
        """She calved, but the insemination that led to it is not Calved."""
        for log in self.inseminations:
            calving = self.linked_calvings.get(log.id)
            if calving is not None and log.status != CALVED:
                yield log, self._calved_finding(log, f'was saved with the calving on {calving}')
        for calving in self.other_calvings:
            fitting = [log for log in self.inseminations if log.id not in self.linked_calvings
                       and abs((calving - self._due(log)).days) <= CALVING_MARGIN_DAYS]
            if any(log.status == CALVED for log in fitting):
                continue
            for log in fitting:
                why = f'was due {self._due(log)} and she calved on {calving}'
                if len(fitting) > 1:
                    why += f', which fits {len(fitting)} inseminations: your decision'
                yield log, self._calved_finding(log, why, certain=len(fitting) == 1)

    def _calved_finding(self, log: BreedingLog, why: str, certain: bool = True) -> Finding:
        return self._finding(
            'calving_not_on_insemination', {'insemination': CALVED} if certain else None,
            f'Insemination {log.id} ({log.insemination_date}) {why}.',
            lambda: InseminationOutcomeService.correct_history(log, CALVED), current={'insemination': log.status})

    def _earlier_confirmed(self, calved: set[BreedingLog]) -> Iterable[Finding]:
        """Still confirmed although she was inseminated again on a later day."""
        for log in self.inseminations[1:]:
            later = [other for other in self.inseminations if other.insemination_date > log.insemination_date]
            if log.status != CONFIRMED or log in calved or not later:
                continue
            if any(other.insemination_date <= self._due(log) for other in later):
                yield self._inseminated_again_before_due(log, later)
            elif self._overdue(log):
                yield self._finding(
                    'insemination_overdue', None,
                    f'Insemination {log.insemination_date} is confirmed, but its expected calving date '
                    f'({self._due(log)}) passed with no calving recorded and she was inseminated '
                    'again: your decision.', current={'insemination': log.status})

    def _inseminated_again_before_due(self, log: BreedingLog, later: list[BreedingLog]) -> Finding:
        kind = 'inseminated_again_before_due'
        reason = (f'Insemination {log.id} ({log.insemination_date}) is confirmed, but she was inseminated again '
                  f'{later[-1].insemination_date}, before it was due ({self._due(log)})')
        since = [day for day in self.other_calvings if day > log.insemination_date]
        current = {'insemination': log.status, 'breeding_status': self.saved['breeding_status']}
        if since:
            return self._finding(kind, None, f'{reason}. She calved on {since[0]}, which does not fit it: your decision.',
                                 current=current)
        ends_pregnancy = (BreedingStatusService.is_marked_pregnant(self.cow)
                          and not any(other.status in (PENDING, CONFIRMED) for other in later))

        def write():
            InseminationOutcomeService.correct_history(log, UNSUCCESSFUL)
            if ends_pregnancy:
                BreedingStatusService.end_pregnancy(self.cow)

        proposed = {'insemination': UNSUCCESSFUL}
        if ends_pregnancy:
            proposed['breeding_status'] = BreedingStatusService.OPEN
            reason += '; no other insemination explains her pregnancy'
        return self._finding(kind, proposed, f'{reason}, and no calving is recorded.', write, current=current)

    def _pregnancy_mark(self) -> Iterable[Finding]:
        if not BreedingStatusService.is_marked_pregnant(self.cow):
            return
        pending = next((log for log in self.inseminations if log.status == PENDING), None)
        confirmed = next((log for log in self.inseminations if log.status == CONFIRMED), None)
        if pending is None:
            return
        marked_on = self._marked_pregnant_on()
        since = marked_on or (confirmed.insemination_date if confirmed else None)
        if since is not None and pending.insemination_date > since:
            yield self._finding(
                'inseminated_after_pregnant', {**self.saved, 'breeding_status': BreedingStatusService.SERVED},
                f'Marked pregnant {marked_on or "(day not recorded)"}, inseminated again '
                f'{pending.insemination_date}; check pending.',
                lambda: BreedingStatusService.end_pregnancy(self.cow))
        elif confirmed is not None:
            yield self._finding(
                'insemination_still_pending', None,
                f'Insemination {confirmed.insemination_date} is already confirmed and {pending.insemination_date} '
                'is still pending: your decision.', current={'insemination': pending.status})
        else:
            yield self._finding(
                'insemination_still_pending', {**self.saved, 'insemination': CONFIRMED},
                f'Marked pregnant {marked_on or "(day not recorded)"}; insemination {pending.insemination_date} '
                'is still pending.',
                lambda: InseminationOutcomeService.apply(self.cow, pending, CONFIRMED, Check()),
                current={**self.saved, 'insemination': pending.status})

    def _marked_pregnant_on(self) -> Optional[date]:
        events = AnimalTimelineEvent.query.filter_by(
            cow_id=self.cow.id, tenant_id=self.cow.tenant_id, event_type=BREEDING_STATUS_UPDATE,
        ).order_by(AnimalTimelineEvent.event_date.desc())
        return next((to_farm_date(event.event_date) for event in events
                     if (event.event_data or {}).get('status') == CONFIRMED), None)

    @staticmethod
    def _due(log: BreedingLog) -> date:
        return log.expected_calving_date or ReproductionService.calculate_milestones(
            log.insemination_date)['expected_calving_date']

    def _overdue(self, log: BreedingLog) -> bool:
        calved = self.cow.last_calving_date
        return self._due(log) < farm_today() and (calved is None or calved < log.insemination_date)

    # -- Timeline --------------------------------------------------------------------------

    def _events(self) -> Iterable[Finding]:
        misfiled = AnimalTimelineEvent.query.filter(
            AnimalTimelineEvent.cow_id == self.cow.id,
            AnimalTimelineEvent.tenant_id == self.cow.tenant_id,
            in_category(GENERAL),
            or_(AnimalTimelineEvent.title.ilike('breeding status changed%'),
                AnimalTimelineEvent.title.ilike('insemination unsuccessful%')),
        ).order_by(AnimalTimelineEvent.id)
        for event in misfiled:
            yield self._finding(
                'breeding_event_as_general', {'event_type': BREEDING_STATUS_UPDATE},
                f'Event {event.id} "{event.title}" is a breeding change.',
                lambda event=event: setattr(event, 'event_type', BREEDING_STATUS_UPDATE),
                current={'event_type': event.event_type})
