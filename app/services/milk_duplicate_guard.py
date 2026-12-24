"""The one rule against two milk records for the same cow, milking date and session.

Every path that saves a record or moves one calls ``check`` before it changes anything. The cow's row
stays locked until the caller commits: two requests for her take turns, and the second one sees what
the first saved. A caller locks one cow per transaction; one that ever saves several cows together
must lock them in id order first, so that two such requests cannot block each other.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from app.models.livestock import Cow
from app.models.supply import MilkLog
from app.repositories.cow_repo import CowRepository
from app.repositories.supply_repo import MilkRepository
from app.utils.api_errors import ApiError, ErrorCode


class MilkDuplicateGuard:
    @staticmethod
    def check(cow: Cow, session: str, day: date, *, moving: Optional[MilkLog] = None) -> None:
        """Raises DUPLICATE_MILK_ENTRY if another record than ``moving`` has that session."""
        CowRepository.lock(cow.id, cow.tenant_id)
        existing = MilkRepository.find_session_log(cow.id, session, day, cow.tenant_id,
                                                   other_than=moving.id if moving else None)
        if existing is None:
            return
        raise ApiError(
            ErrorCode.DUPLICATE_MILK_ENTRY,
            f"{cow.name or cow.tag_number}'s {session.lower()} milk for {day.isoformat()} is already recorded "
            f'({float(existing.amount_liters):g} L). Edit that record instead of adding another.',
            409, existing_log_id=existing.id)
