"""The one shape of medicine in health records and their answers: a list of texts, e.g. ``["Penicillin 10 ml"]``.

Records saved earlier may hold a single text, or ``{name, dose}`` entries; they are read into the same shape.
"""
from __future__ import annotations

from typing import Optional

from app.utils.api_errors import ApiError, ErrorCode


def as_list(saved) -> list[str]:
    """Medicine as it is returned, whatever shape it was saved in. A single text is one medicine."""
    if saved is None:
        return []
    entries = saved if isinstance(saved, list) else [saved]
    return [text for text in map(_as_text, entries) if text]


def parse(sent) -> Optional[list[str]]:
    """Medicine as it is saved, or None when there is none. One text with commas lists several medicines."""
    if sent in (None, '', []):
        return None
    entries = sent.split(',') if isinstance(sent, str) else sent
    if not isinstance(entries, list) or not all(_is_medicine(entry) for entry in entries):
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'medications must be a list of texts.', 400,
                       fields={'medications': 'invalid'})
    return as_list(entries) or None


def in_event_data(data: dict) -> dict:
    """A health event's data with its medicine, if it says any, as ``medications``."""
    if not {'medications', 'medication'} & data.keys():
        return data
    saved = data['medications'] if 'medications' in data else data['medication']
    return {**{key: value for key, value in data.items() if key != 'medication'}, 'medications': as_list(saved)}


def _is_medicine(entry) -> bool:
    return isinstance(entry, str) or (isinstance(entry, dict) and isinstance(entry.get('name'), str))


def _as_text(entry) -> str:
    if not isinstance(entry, dict):
        return str(entry).strip()
    name, dose = (str(entry.get(key) or '').strip() for key in ('name', 'dose'))
    return f'{name} ({dose})' if name and dose else name or dose
