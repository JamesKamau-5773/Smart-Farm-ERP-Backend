"""``calving_details``: a calving on the timeline as the API returns it."""
from __future__ import annotations

from app.models.livestock import AnimalTimelineEvent
from app.repositories.calving_repo import CALVING_EVENT
from app.repositories.cow_repo import CowRepository
from app.repositories.user_repo import UserRepository
from app.services.access_policy import HERD_CALVING_UNDO, allows
from app.services.animal_archive_service import AnimalArchiveService
from app.services.calving_facts import Calving
from app.services.calving_undo_rules import blocked_by
from app.utils.current_user import live_user
from app.utils.user_display import name_for_user


def is_calving(event: AnimalTimelineEvent) -> bool:
    return event.event_type == CALVING_EVENT


def calving_details(calving: Calving) -> dict:
    """``can_undo`` is for the signed-in user; ``blocked_by`` is about the calving alone."""
    codes = [] if calving.is_undone else blocked_by(calving)
    births = calving.births()
    return {
        'calving_id': calving.event.id,
        'date': calving.day.isoformat(),
        'calves': [{'id': calf.id, 'name': calf.name, 'tag': AnimalArchiveService.original_tag(calf),
                    'sex': births[calf.id].sex, 'delivery_outcome': births[calf.id].delivery_outcome}
                   for calf in calving.calves],
        'can_undo': not calving.is_undone and not codes and allows(live_user(), HERD_CALVING_UNDO),
        'blocked_by': codes,
        'needs_milking_status': calving.needs_milking_status,
        'undone': _undone(calving) if calving.is_undone else None,
    }


def _undone(calving: Calving) -> dict:
    record = calving.record
    user = UserRepository.by_ids({record.undone_by} - {None}, record.tenant_id).get(record.undone_by)
    return {'at': record.undone_at.isoformat(), 'by_name': name_for_user(user), 'reason': record.undo_reason}


def calving_details_of(event: AnimalTimelineEvent) -> dict:
    return calving_details(Calving.load(event, CowRepository.get_by_id(event.cow_id, tenant_id=event.tenant_id)))
