"""Does any table hold a record about these animals? New tables that point to cows count by themselves."""
from __future__ import annotations

from typing import Iterable

from sqlalchemy import exists, or_, select

from app import db
from app.models.genetics import GeneticProfile, GeneticTraitScore
from app.models.livestock import AnimalTimelineEvent, Cow

# Come with an animal's birth or are about her rather than recorded for her.
_NOT_BY_THEMSELVES = {'notifications', AnimalTimelineEvent.__tablename__, GeneticProfile.__tablename__}


def _pointing_to_animals(ids: list[int], tenant_id: int):
    for table in db.metadata.sorted_tables:
        if table.name in _NOT_BY_THEMSELVES:
            continue
        for key in table.foreign_keys:
            if key.column.table is Cow.__table__:
                where = [key.parent.in_(ids)]
                if 'tenant_id' in table.c:
                    where.append(table.c.tenant_id == tenant_id)
                yield exists(select(1).select_from(table).where(*where))


def have_records(ids: Iterable[int], tenant_id: int) -> bool:
    """Feeding, health, milk, breeding, costs, calves of their own, or notes; not their own birth,
    nor the genetic scores worked out from their parents."""
    ids = list(ids)
    if not ids:
        return False
    event = exists(select(1).where(AnimalTimelineEvent.tenant_id == tenant_id, AnimalTimelineEvent.cow_id.in_(ids),
                                   AnimalTimelineEvent.event_type != 'birth'))
    entered_scores = exists(
        select(1).select_from(GeneticProfile).outerjoin(GeneticTraitScore, GeneticTraitScore.profile_id == GeneticProfile.id)
        .where(GeneticProfile.tenant_id == tenant_id, GeneticProfile.cow_id.in_(ids),
               or_(GeneticProfile.source != GeneticProfile.SOURCE_PROJECTED,
                   GeneticTraitScore.scored_source != GeneticTraitScore.SCORED_SOURCE_SYSTEM)))
    return bool(db.session.query(or_(event, entered_scores, *_pointing_to_animals(ids, tenant_id))).scalar())
