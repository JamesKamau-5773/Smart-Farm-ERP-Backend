"""The category of an animal timeline event (Health, Breeding or General), from its type.

The one place it is decided; it is never stored. ``CATEGORY_TYPES`` is the rule: a type that is
in no list is General.
"""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy import func

from app.models.livestock import AnimalTimelineEvent
from app.utils.api_errors import ApiError, ErrorCode

BREEDING_STATUS_UPDATE = 'breeding_status_update'
INSEMINATION = 'breeding'
DRY_OFF = 'dry_off'

HEALTH, BREEDING, GENERAL = 'Health', 'Breeding', 'General'
CATEGORY_TYPES = {
    HEALTH: frozenset({'health', 'medical', 'medical_record', 'medical_visit', 'vet_visit',
                       'veterinary_visit', 'clinical_visit'}),
    BREEDING: frozenset({INSEMINATION, BREEDING_STATUS_UPDATE, 'heat_observation', 'calving', 'birth',
                         DRY_OFF}),
}
CATEGORIES = (HEALTH, BREEDING, GENERAL)
ALL = 'All'
_SEPARATORS = r'[\s-]+'


def category_of(event_type: Optional[str]) -> str:
    normalized = re.sub(_SEPARATORS, '_', (event_type or '').strip().lower())
    return next((name for name, types in CATEGORY_TYPES.items() if normalized in types), GENERAL)


def parse_category(raw: Optional[str]) -> Optional[str]:
    """The category asked for in ``?category=``; None (also for All) means every event."""
    wanted = (raw or ALL).strip().lower()
    if wanted == ALL.lower():
        return None
    for name in CATEGORIES:
        if wanted == name.lower():
            return name
    raise ApiError(ErrorCode.VALIDATION_ERROR, f"category must be one of {ALL}, {', '.join(CATEGORIES)}.", 400,
                   fields={'category': 'invalid'})


def in_category(category: str):
    """The same rule as ``category_of``, as a database filter."""
    event_type = func.regexp_replace(func.lower(func.trim(AnimalTimelineEvent.event_type)), _SEPARATORS, '_', 'g')
    if category == GENERAL:
        return event_type.notin_(frozenset().union(*CATEGORY_TYPES.values()))
    return event_type.in_(CATEGORY_TYPES[category])
