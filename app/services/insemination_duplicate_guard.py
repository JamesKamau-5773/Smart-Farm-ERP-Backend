"""The one rule against recording the same insemination twice: same cow, same day, same bull or straw.

Every route that records or edits an insemination calls ``check`` before it changes anything, so a refusal
leaves nothing behind. The cow's row stays locked until the caller commits: two identical requests
take turns, and the second one sees what the first saved.
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from app.models.livestock import BreedingLog, Cow, SemenInventory
from app.repositories.breeding_repo import BreedingLogRepository
from app.repositories.cow_repo import CowRepository
from app.utils.api_errors import ApiError, ErrorCode

CONFIRM_FIELD = 'confirm_repeat'


class InseminationDuplicateGuard:
    @classmethod
    def check(cls, cow: Cow, day: date, *, semen: Optional[SemenInventory], external_sire_code: Optional[str],
              data: dict, editing: Optional[BreedingLog] = None) -> None:
        """Raises DUPLICATE_INSEMINATION unless the request confirms a second service (a JSON ``true``).
        An edit that keeps the cow, the day and the bull is not a new match: its other details are free."""
        CowRepository.lock(cow.id, cow.tenant_id)
        if data.get(CONFIRM_FIELD) is True:
            return
        wanted = cls._sire(semen, external_sire_code)
        matches = [log for log in BreedingLogRepository.list_by_cow(cow.id, cow.tenant_id)
                   if log.insemination_date == day and wanted & cls._sire_of(log)]
        if matches and editing not in matches:
            existing = matches[0]
            raise ApiError(
                ErrorCode.DUPLICATE_INSEMINATION,
                f'This insemination on {day.isoformat()} is already recorded. Confirm it if she was served a second time.',
                409, details={'existing_id': existing.id, 'date': day.isoformat()})

    @classmethod
    def _sire_of(cls, log: BreedingLog) -> set[str]:
        return cls._sire(log.semen, log.external_sire_code)

    @classmethod
    def _sire(cls, semen: Optional[SemenInventory], external_sire_code: Optional[str]) -> set[str]:
        """Every name the bull or straw goes by: a vet may write the bull's name or the straw's code."""
        return cls._names([semen.bull_name, semen.straw_code] if semen else [external_sire_code])

    @staticmethod
    def _names(values: Iterable[Optional[str]]) -> set[str]:
        return {' '.join(value.split()).casefold() for value in values if value and value.strip()}
