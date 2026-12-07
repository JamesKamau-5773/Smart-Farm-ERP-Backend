"""Masking personal data for logs. The only place that decides how much of a phone number,
email or name may appear in a log line.

* Phone: country code and last three digits (``+254*****678``), from the E.164 form
  (app/utils/phone.py) when the value parses, otherwise only the last three digits.
* Email: first character of the local part and the domain (``j***@example.com``).
* Name: first character of each word (``J*** K***``).
* Database errors: the PostgreSQL ``DETAIL:`` part is redacted. It quotes the stored values
  (``Key (email)=(...) already exists``, ``Failing row contains (...)``); ``hide_parameters``
  (config.py) only hides the bound parameters, not this server text.

Secrets and tokens are never masked-and-logged: they must not be logged at all.
"""
from __future__ import annotations

import re
from typing import Optional

from app.utils.phone import try_to_e164

MASK = '*****'
REDACTED = '<redacted>'
# From "DETAIL:" to the next part of the error (SQLAlchemy's [SQL: ...], HINT, CONTEXT), a blank
# line or the end, so a value spanning several lines is redacted whole.
_DB_ERROR_DETAIL = re.compile(r'(DETAIL:)[^\S\n]*.*?(?=\n\[SQL:|\nHINT:|\nCONTEXT:|\n\n|\Z)', re.DOTALL)


def mask_phone(value: Optional[str]) -> str:
    raw = str(value or '').strip()
    if not raw:
        return ''
    e164 = try_to_e164(raw) or (try_to_e164(f'+{raw}') if raw.isdigit() else None)
    if e164:
        country_code_length = 4 if e164.startswith('+254') else 3
        return f'{e164[:country_code_length]}{MASK}{e164[-3:]}'
    digits = ''.join(ch for ch in raw if ch.isdigit())
    return f'{MASK}{digits[-3:]}' if len(digits) >= 3 else MASK


def mask_email(value: Optional[str]) -> str:
    raw = str(value or '').strip()
    if not raw:
        return ''
    local, at, domain = raw.partition('@')
    if not at:
        return MASK
    return f'{local[:1]}***@{domain}'


def mask_name(value: Optional[str]) -> str:
    words = str(value or '').split()
    return ' '.join(f'{word[:1]}***' for word in words)


def redact_db_error_detail(text: str) -> str:
    if 'DETAIL:' not in text:
        return text
    return _DB_ERROR_DETAIL.sub(rf'\1  {REDACTED}', text)
