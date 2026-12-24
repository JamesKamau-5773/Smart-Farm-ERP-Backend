"""Read-only check of what the ledger-farm rule (app/services/ledger_farm.py) needs, for production use
(scripts/check_ledger_farms.py). It reads and never writes.

- accounts with no active farm: a new money entry there is refused (``no_farm``) unless a farm is named;
- accounts with more than one active farm: an entry that names no farm is refused (``several_farms``);
- money entries with no farm: ledger entries and receipts saved before the guard, per account
  (scripts/repair_ledger_farms.py decides and writes their farm).

The platform workspace is left out: it never has farms by design.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func

from app import db
from app.models.farm import Farm
from app.models.finance import Receipt, Transaction
from app.models.tenant import Tenant


@dataclass(frozen=True)
class AccountFarms:
    tenant_id: int
    name: str
    account_active: bool
    active_farm_ids: tuple[int, ...]


@dataclass(frozen=True)
class LedgerFarmReport:
    no_active_farm: list[AccountFarms] = field(default_factory=list)
    several_active_farms: list[AccountFarms] = field(default_factory=list)
    entries_without_farm: dict[int, int] = field(default_factory=dict)   # tenant id -> ledger entries
    receipts_without_farm: dict[int, int] = field(default_factory=dict)  # tenant id -> receipts

    @property
    def clean(self) -> bool:
        return not (self.no_active_farm or self.several_active_farms
                    or self.entries_without_farm or self.receipts_without_farm)


class LedgerFarmCheck:
    @staticmethod
    def report(tenant_id: int | None = None) -> LedgerFarmReport:
        accounts = LedgerFarmCheck._accounts(tenant_id)
        return LedgerFarmReport(
            no_active_farm=[a for a in accounts if not a.active_farm_ids],
            several_active_farms=[a for a in accounts if len(a.active_farm_ids) > 1],
            entries_without_farm=LedgerFarmCheck._without_farm(Transaction, tenant_id),
            receipts_without_farm=LedgerFarmCheck._without_farm(Receipt, tenant_id),
        )

    @staticmethod
    def _accounts(tenant_id: int | None) -> list[AccountFarms]:
        active_farms = func.array_remove(
            func.array_agg(db.case((Farm.is_active.is_(True), Farm.id))), None)
        query = (db.session.query(Tenant.id, Tenant.name, Tenant.is_active, active_farms)
                 .outerjoin(Farm, Farm.tenant_id == Tenant.id)
                 .filter(Tenant.is_platform.is_(False))
                 .group_by(Tenant.id, Tenant.name, Tenant.is_active)
                 .order_by(Tenant.id))
        if tenant_id is not None:
            query = query.filter(Tenant.id == tenant_id)
        return [AccountFarms(row[0], row[1], bool(row[2]), tuple(sorted(row[3] or ()))) for row in query.all()]

    @staticmethod
    def _without_farm(model, tenant_id: int | None) -> dict[int, int]:
        query = (db.session.query(model.tenant_id, func.count(model.id))
                 .filter(model.farm_id.is_(None))
                 .group_by(model.tenant_id).order_by(model.tenant_id))
        if tenant_id is not None:
            query = query.filter(model.tenant_id == tenant_id)
        return {row[0]: row[1] for row in query.all()}
