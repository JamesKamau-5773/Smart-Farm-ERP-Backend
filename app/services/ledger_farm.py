"""Which farm a ledger entry belongs to, and the guard that no entry is saved without one.

The one rule, for new entries and for the repair of old ones (scripts/repair_ledger_farms.py):
the farm named (the session's, or the buyer's), when it is one of the account's farms; else the
account's only active farm. When neither decides it, nothing is saved.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import event, select

from app.models.farm import Farm
from app.models.finance import Transaction
from app.utils.api_errors import ApiError, ErrorCode

NO_FARM = 'no_farm'            # the account has no active farm
SEVERAL_FARMS = 'several_farms'  # it has more than one, and none was named
OTHER_FARM = 'other_farm'      # the farm named belongs to another account


class LedgerFarmRefused(ApiError, ValueError):
    """Also a ValueError, so a route that answers ValueError with 400/422 refuses it rather than failing with 500."""

    def __init__(self, reason: str):
        super().__init__(ErrorCode.LEDGER_FARM_REQUIRED,
                         'Nothing was saved: this money entry must belong to one of your farms, and none could be decided.',
                         details={'reason': reason})
        self.reason = reason


class LedgerFarm:
    @staticmethod
    def decide(farms: list[tuple[int, bool]], named: Optional[int]) -> int:
        """``farms``: the account's (id, is_active). Raises LedgerFarmRefused when the farm cannot be decided."""
        if named is not None:
            if any(farm_id == named for farm_id, _ in farms):
                return named
            raise LedgerFarmRefused(OTHER_FARM)
        active = [farm_id for farm_id, is_active in farms if is_active]
        if len(active) == 1:
            return active[0]
        raise LedgerFarmRefused(SEVERAL_FARMS if active else NO_FARM)

    @staticmethod
    def farms_of(connection, tenant_id: int) -> list[tuple[int, bool]]:
        rows = connection.execute(select(Farm.id, Farm.is_active).where(Farm.tenant_id == tenant_id)).all()
        return [(row.id, bool(row.is_active)) for row in rows]


@event.listens_for(Transaction, 'before_insert')
def entry_names_its_farm(mapper, connection, target: Transaction) -> None:
    """Every new ledger entry gets its farm here, or is refused: writers need not repeat the rule."""
    target.farm_id = LedgerFarm.decide(LedgerFarm.farms_of(connection, target.tenant_id), target.farm_id)
