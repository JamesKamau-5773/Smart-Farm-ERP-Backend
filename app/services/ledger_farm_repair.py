"""Ledger entries saved without a farm, and the farm each should have (scripts/repair_ledger_farms.py).

Each gets its farm by the rule new entries follow (LedgerFarm.decide): its buyer's farm when the entry names a
Buyers-ledger buyer that has one, else the account's only active farm. Buyers of the Buyers page (customers) belong
to the account and name no farm, so their deliveries and payments take the account's farm. An entry whose farm
cannot be decided is listed with the reason and never written.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app import db
from app.models.finance import Buyer, Transaction
from app.services.ledger_farm import LedgerFarm, LedgerFarmRefused
from app.utils.clock import to_farm_date


@dataclass(frozen=True)
class Finding:
    transaction_id: int
    tenant_id: int
    kind: str
    status: str
    day: str                 # Nairobi date of the entry
    proposed_farm_id: Optional[int]
    refused: Optional[str]   # why no farm can be decided; None when proposed_farm_id is set


class LedgerFarmRepair:
    @staticmethod
    def findings(tenant_id: Optional[int] = None) -> list[Finding]:
        query = db.session.query(Transaction, Buyer.farm_id).outerjoin(
            Buyer, (Buyer.id == Transaction.buyer_id) & (Buyer.tenant_id == Transaction.tenant_id),
        ).filter(Transaction.farm_id.is_(None))
        if tenant_id is not None:
            query = query.filter(Transaction.tenant_id == tenant_id)
        connection, farms_by_tenant, found = db.session.connection(), {}, []
        for entry, buyer_farm_id in query.order_by(Transaction.tenant_id, Transaction.id):
            farms = farms_by_tenant.setdefault(entry.tenant_id, LedgerFarm.farms_of(connection, entry.tenant_id))
            try:
                proposed, refused = LedgerFarm.decide(farms, buyer_farm_id), None
            except LedgerFarmRefused as refusal:
                proposed, refused = None, refusal.reason
            found.append(Finding(entry.id, entry.tenant_id, f'{entry.transaction_type.value} {entry.category.value}',
                                 entry.status, str(to_farm_date(entry.timestamp) or ''), proposed, refused))
        return found

    @staticmethod
    def apply(findings: list[Finding]) -> int:
        """Writes the decided farms. The caller commits."""
        written = 0
        for finding in findings:
            if finding.proposed_farm_id is None:
                continue
            written += Transaction.query.filter(
                Transaction.id == finding.transaction_id, Transaction.tenant_id == finding.tenant_id,
                Transaction.farm_id.is_(None),
            ).update({Transaction.farm_id: finding.proposed_farm_id}, synchronize_session=False)
        return written
