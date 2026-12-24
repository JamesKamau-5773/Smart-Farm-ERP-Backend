"""Animal timeline events as the API returns them."""
from __future__ import annotations

import re
from typing import Iterable, Optional

from app.models.livestock import AnimalTimelineEvent, BreedingLog
from app.models.user import User
from app.repositories.breeding_repo import BreedingLogRepository
from app.repositories.user_repo import UserRepository
from app.services import medicine
from app.services.breeding_status_service import BreedingStatusService
from app.services.calving_view import calving_details_of, is_calving
from app.services.timeline_categories import BREEDING_STATUS_UPDATE, DRY_OFF, HEALTH, INSEMINATION, category_of
from app.utils.user_display import name_for_user


# Older versions saved the outcome of the moment in an insemination's description.
_SAVED_OUTCOME = re.compile(r'^Status: \w+ \| ')


def _data(event: AnimalTimelineEvent) -> dict:
    """The event's saved data. Notes written by people may carry anything here."""
    return event.event_data if isinstance(event.event_data, dict) else {}


def _log_id(event: AnimalTimelineEvent) -> Optional[int]:
    log_id = _data(event).get('breeding_log_id')
    return log_id if type(log_id) is int else None


def _is_insemination_event(event: AnimalTimelineEvent) -> bool:
    return event.event_type == INSEMINATION and _log_id(event) is not None


def _description(event: AnimalTimelineEvent) -> Optional[str]:
    if event.description and _is_insemination_event(event):
        return _SAVED_OUTCOME.sub('', event.description)
    return event.description


def _is_pregnant_event(event: AnimalTimelineEvent) -> bool:
    return (event.event_type == BREEDING_STATUS_UPDATE
            and _data(event).get('status') == BreedingStatusService.PREGNANT)


def _insemination(log: Optional[BreedingLog]) -> Optional[dict]:
    if log is None:
        return None
    return {
        'id': log.id,
        'date': log.insemination_date.isoformat(),
        'bull_name': log.semen.bull_name if log.semen else None,
        'straw_code': log.semen.straw_code if log.semen else log.external_sire_code,
    }


def insemination_details(log: Optional[BreedingLog]) -> Optional[dict]:
    """The insemination as it stands now, not as it was when the event was saved."""
    if log is None:
        return None
    expected = log.expected_calving_date
    return {**_insemination(log), 'outcome': log.status,
            'expected_calving_date': expected.isoformat() if expected else None}


def _pregnancy_details(event: AnimalTimelineEvent, log: Optional[BreedingLog], recorder: Optional[User]) -> dict:
    """What is known about a Pregnant event; None for anything that was not recorded."""
    data = _data(event)
    expected = data.get('expected_calving_date')
    if expected is None and log is not None and log.expected_calving_date is not None:
        expected = log.expected_calving_date.isoformat()
    return {
        'insemination': _insemination(log),
        'expected_calving_date': expected,
        'confirmation_method': data.get('confirmation_method'),
        'recorded_by': _person(recorder),
    }


def _person(user: Optional[User]) -> Optional[dict]:
    return {'id': user.id, 'name': name_for_user(user)} if user else None


def _drying_details(event: AnimalTimelineEvent, recorder: Optional[User]) -> dict:
    """What was confirmed when she was dried, and by whom; None for anything not recorded."""
    data = _data(event)
    return {
        **{key: data.get(key) for key in ('dry_date', 'reason', 'notes', 'expected_calving_date')},
        'confirmed_by': _person(recorder),
        'confirmed_at': event.created_at.isoformat() if event.created_at else None,
    }


def _event_data(event: AnimalTimelineEvent):
    """As saved, with a health event's medicine in its one shape."""
    data = event.event_data or {}
    if isinstance(data, dict) and category_of(event.event_type) == HEALTH:
        return medicine.in_event_data(data)
    return data


def serialize_events(events: Iterable[AnimalTimelineEvent], tenant_id: int) -> list[dict]:
    events = list(events)
    pregnant = [event for event in events if _is_pregnant_event(event)]
    inseminations = [event for event in events if _is_insemination_event(event)]
    logs = BreedingLogRepository.by_ids({_log_id(event) for event in pregnant + inseminations} - {None}, tenant_id)
    dry_offs = [event for event in events if event.event_type == DRY_OFF]
    recorders = UserRepository.by_ids({event.created_by for event in pregnant + dry_offs} - {None}, tenant_id)
    return [
        {
            'id': event.id,
            'cow_id': event.cow_id,
            'tenant_id': event.tenant_id,
            'event_type': event.event_type,
            'category': category_of(event.event_type),
            'title': event.title,
            'description': _description(event),
            'event_date': event.event_date.isoformat() if event.event_date else None,
            'event_data': _event_data(event),
            'insemination_details': insemination_details(logs.get(_log_id(event)))
            if _is_insemination_event(event) else None,
            'pregnancy_details': _pregnancy_details(
                event, logs.get(_log_id(event)), recorders.get(event.created_by),
            ) if _is_pregnant_event(event) else None,
            'calving_details': calving_details_of(event) if is_calving(event) else None,
            'drying_details': _drying_details(event, recorders.get(event.created_by))
            if event.event_type == DRY_OFF else None,
            'created_by': event.created_by,
            'created_at': event.created_at.isoformat() if event.created_at else None,
        }
        for event in events
    ]
