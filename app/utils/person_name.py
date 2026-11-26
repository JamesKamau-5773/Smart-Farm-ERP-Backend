"""The one rule for people's names (BR-033): a name is never a phone number.

* ``person_name(raw)``: the name to show, or None when there is no real name (empty, or a phone
  number). Responses send None, never a placeholder: the frontend words the fallback from the role.
* ``require_person_name(raw, field)``: the name to store, or ``NAME_REQUIRED`` / ``NAME_IS_PHONE``
  with ``fields: {field: "required" | "is_phone"}``.

docs/production-checklist.md (Phase 1c) counts stored names with the same rule in SQL
(``PHONE_LIKE_SQL``); tests/test_person_names.py keeps the two in step.
"""
from __future__ import annotations

import re
from typing import Optional

from app.utils.api_errors import ApiError, ErrorCode

MIN_PHONE_DIGITS = 9
_PHONE_CHARACTERS = re.compile(r'^[0-9\s+\-()]+$')
# The same rule for a column, in PostgreSQL.
PHONE_LIKE_SQL = (
    "(btrim({column}) ~ '^[0-9[:space:]+()-]+$' "
    f"AND length(regexp_replace({{column}}, '[^0-9]', '', 'g')) >= {MIN_PHONE_DIGITS})"
)


def looks_like_phone(text) -> bool:
    """Only digits, spaces, ``+ - ( )``, with at least nine digits."""
    value = str(text or '').strip()
    return bool(_PHONE_CHARACTERS.match(value)) and sum(ch.isdigit() for ch in value) >= MIN_PHONE_DIGITS


def person_name(raw) -> Optional[str]:
    value = str(raw or '').strip() if isinstance(raw, str) or raw is None else ''
    if not value or looks_like_phone(value):
        return None
    return value


def name_field(data: dict, *keys: str) -> tuple:
    """``(value, field)``: the first of ``keys`` with a value, named as the request named it."""
    for key in keys:
        if isinstance(data.get(key), str) and data[key].strip():
            return data[key], key
    sent = next((key for key in keys if key in data), keys[0])
    return data.get(sent), sent


def require_person_name(raw, field: str) -> str:
    if isinstance(raw, str) and looks_like_phone(raw):
        raise ApiError(ErrorCode.NAME_IS_PHONE, f"{field} must be a person's name, not a phone number.",
                       fields={field: 'is_phone'})
    name = person_name(raw)
    if name is None:
        raise ApiError(ErrorCode.NAME_REQUIRED, f'{field} is required.', fields={field: 'required'})
    return name
