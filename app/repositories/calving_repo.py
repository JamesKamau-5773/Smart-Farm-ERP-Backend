from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from sqlalchemy import and_, or_

from app.models.calving import CalvingRecord
from app.models.livestock import AnimalTimelineEvent, Cow

CALVING_EVENT = 'calving'
BIRTH_EVENT = 'birth'


class CalvingRepository:
    """Calvings: the mother's timeline events of that type. Undone ones are kept but never counted."""

    @staticmethod
    def get_event(calving_id: int, mother_id: int, tenant_id: int) -> Optional[AnimalTimelineEvent]:
        return AnimalTimelineEvent.query.filter_by(
            id=calving_id, cow_id=mother_id, tenant_id=tenant_id, event_type=CALVING_EVENT).first()

    @staticmethod
    def counted(mother_id: int, tenant_id: int) -> list[AnimalTimelineEvent]:
        return (
            AnimalTimelineEvent.query
            .outerjoin(CalvingRecord, CalvingRecord.event_id == AnimalTimelineEvent.id)
            .filter(AnimalTimelineEvent.cow_id == mother_id, AnimalTimelineEvent.tenant_id == tenant_id,
                    AnimalTimelineEvent.event_type == CALVING_EVENT, CalvingRecord.undone_at.is_(None))
            .order_by(AnimalTimelineEvent.id).all()
        )

    @staticmethod
    def record_of(event: AnimalTimelineEvent) -> Optional[CalvingRecord]:
        return CalvingRecord.query.filter_by(event_id=event.id, tenant_id=event.tenant_id).first()

    @staticmethod
    def calves(tenant_id: int, ids: Iterable[int], *, dam_id: Optional[int] = None,
               born_on: Optional[date] = None) -> list[Cow]:
        """These animals, and (with ``dam_id``) every other calf she had that day."""
        wanted = Cow.id.in_(list(ids))
        if dam_id is not None:
            wanted = or_(wanted, and_(Cow.dam_id == dam_id, Cow.date_of_birth == born_on))
        return Cow.query.filter(Cow.tenant_id == tenant_id, wanted).order_by(Cow.id).all()

    @staticmethod
    def births(calf_ids: Iterable[int], tenant_id: int) -> dict[int, AnimalTimelineEvent]:
        """Each calf's own birth event (the first, should there be more), by calf."""
        events = AnimalTimelineEvent.query.filter(
            AnimalTimelineEvent.cow_id.in_(list(calf_ids)), AnimalTimelineEvent.tenant_id == tenant_id,
            AnimalTimelineEvent.event_type == BIRTH_EVENT).order_by(AnimalTimelineEvent.id.desc())
        return {event.cow_id: event for event in events}

    @staticmethod
    def undone_calf_ids(tenant_id: int) -> list[int]:
        """Calves that were never born: reports leave them out."""
        records = CalvingRecord.query.filter(
            CalvingRecord.tenant_id == tenant_id, CalvingRecord.undone_at.isnot(None))
        return [calf_id for record in records for calf_id in record.calf_ids or ()]
