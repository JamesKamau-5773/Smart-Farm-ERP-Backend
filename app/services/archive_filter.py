"""The ``status`` filter of a list that hides archived records: ``active`` (the default), ``archived`` or ``all``.
One rule for every such list (buyers of the Buyers page, Buyers-ledger buyers)."""
from __future__ import annotations

from typing import Optional

from app.utils.api_errors import ApiError, ErrorCode

ACTIVE, ARCHIVED, ALL = 'active', 'archived', 'all'
LIST_STATUSES = (ACTIVE, ARCHIVED, ALL)


def list_status(raw: Optional[str]) -> str:
    """The filter asked for; 400 VALIDATION_ERROR (``fields.status = invalid``) for any other value."""
    key = (raw or ACTIVE).strip().lower()
    if key not in LIST_STATUSES:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'status must be one of active, archived, all.',
                       fields={'status': 'invalid'})
    return key
