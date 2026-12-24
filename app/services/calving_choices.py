"""Owner of what may be said about a birth: its outcome (required) and how easy it was (optional)."""
from __future__ import annotations

from typing import Optional

from app.utils.api_errors import ApiError, ErrorCode

LIVE_BIRTH, STILLBORN = 'Live Birth', 'Stillborn'
DELIVERY_OUTCOMES = (LIVE_BIRTH, STILLBORN)
CALVING_EASE = ('Normal', 'Assisted', 'Difficult', 'Caesarean')
_OLDER_NAMES = {'unassisted': 'Normal'}
_EASE_BY_NAME = {**{ease.lower(): ease for ease in CALVING_EASE}, **_OLDER_NAMES}


def choices() -> dict:
    return {'calving_ease': list(CALVING_EASE), 'delivery_outcome': list(DELIVERY_OUTCOMES)}


def parse_ease(raw) -> Optional[str]:
    """Its name in CALVING_EASE, or None when it was not given."""
    given = '' if raw is None else str(raw).strip()
    if not given:
        return None
    if given.lower() not in _EASE_BY_NAME:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f"calving_ease must be one of {', '.join(CALVING_EASE)}.", 400,
                       fields={'calving_ease': 'invalid'})
    return _EASE_BY_NAME[given.lower()]


def require_outcome(raw) -> str:
    outcome = '' if raw is None else str(raw).strip()
    if not outcome:
        raise ApiError(ErrorCode.VALIDATION_ERROR,
                       f"delivery_outcome is required: {' or '.join(DELIVERY_OUTCOMES)}.", 400,
                       fields={'delivery_outcome': 'required'})
    return outcome


def describe(outcome: str, ease: Optional[str]) -> str:
    """The sentence on the mother's timeline; only what was recorded."""
    return f'Delivery outcome: {outcome}.' + (f' Calving ease: {ease}.' if ease else '')
