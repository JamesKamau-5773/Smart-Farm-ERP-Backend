"""One recorded calving with everything known about it: its day, calves, insemination and undo."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from app.models.calving import CalvingRecord
from app.models.livestock import AnimalTimelineEvent, BreedingLog, Cow
from app.repositories.breeding_repo import BreedingLogRepository
from app.repositories.calving_repo import CalvingRepository
from app.utils.clock import to_farm_date


def calving_data(event: Optional[AnimalTimelineEvent]) -> dict:
    return event.event_data if event is not None and isinstance(event.event_data, dict) else {}


def _recorded(*values) -> Optional[str]:
    """The first that is text. Notes written by people may carry anything here."""
    return next((value for value in values if isinstance(value, str) and value.strip()), None)


@dataclass(frozen=True)
class Birth:
    """How one calf was born, as recorded; None for what was not."""
    sex: Optional[str]
    delivery_outcome: Optional[str]


def calving_day(event: AnimalTimelineEvent) -> date:
    return to_farm_date(event.event_date)


@dataclass(frozen=True)
class Calving:
    event: AnimalTimelineEvent
    mother: Cow
    record: Optional[CalvingRecord]
    calves: tuple[Cow, ...]
    insemination: Optional[BreedingLog]

    @property
    def day(self) -> date:
        return calving_day(self.event)

    @property
    def is_undone(self) -> bool:
        return self.record is not None and self.record.undone_at is not None

    @property
    def saved_state(self) -> Optional[CalvingRecord]:
        """The mother just before this calving; None when an older version did not keep it."""
        return self.record if self.record is not None and self.record.state_saved else None

    @property
    def needs_milking_status(self) -> bool:
        return not self.is_undone and self.saved_state is None

    def births(self) -> dict[int, Birth]:
        """By calf id. The calving speaks only for the calf registered with it; a twin has its own birth event."""
        events = CalvingRepository.births([calf.id for calf in self.calves], self.mother.tenant_id)
        calving = calving_data(self.event)
        found = {}
        for calf in self.calves:
            own, birth = calving if calving.get('calf_id') == calf.id else {}, calving_data(events.get(calf.id))
            found[calf.id] = Birth(sex=_recorded(own.get('calf_sex'), birth.get('gender')),
                                   delivery_outcome=_recorded(own.get('delivery_outcome'), birth.get('delivery_outcome')))
        return found

    @classmethod
    def load(cls, event: AnimalTimelineEvent, mother: Cow) -> 'Calving':
        record = CalvingRepository.record_of(event)
        log_id = calving_data(event).get('breeding_log_id')
        return cls(event=event, mother=mother, record=record, calves=tuple(cls._calves(event, mother, record)),
                   insemination=BreedingLogRepository.get_by_id_for_tenant(log_id, mother.tenant_id)
                   if type(log_id) is int else None)

    @staticmethod
    def _calves(event: AnimalTimelineEvent, mother: Cow, record: Optional[CalvingRecord]) -> list[Cow]:
        """The calf registered with the calving and its twins: her other calves born that day. Those
        registered with another calving belong to that one."""
        if record is not None and record.undone_at is not None:
            return CalvingRepository.calves(mother.tenant_id, record.calf_ids or ())
        own = calving_data(event).get('calf_id')
        others = {calving_data(other).get('calf_id')
                  for other in CalvingRepository.counted(mother.id, mother.tenant_id) if other.id != event.id}
        others.update(CalvingRepository.undone_calf_ids(mother.tenant_id))
        found = CalvingRepository.calves(mother.tenant_id, [own] if type(own) is int else [],
                                         dam_id=mother.id, born_on=calving_day(event))
        return [calf for calf in found if calf.id == own or calf.id not in others]
