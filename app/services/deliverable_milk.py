"""The milk a farm can deliver on a day, from the app's one rule for milk left (MilkInventoryRepository):
the saleable milk less calf feeding, buyer (bulk) sales and deliveries."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from app.repositories.milk_disposition_repo import MilkDispositionRepository, MilkInventoryRepository


@dataclass(frozen=True)
class DeliverableMilk:
    """``available`` is for the whole day, what was already delivered included; None: no milk recorded."""
    available: Optional[Decimal]
    delivered: Decimal

    @classmethod
    def on(cls, tenant_id: int, day: date) -> 'DeliverableMilk':
        summary = MilkInventoryRepository.summary_for_date(tenant_id=tenant_id, inventory_date=day)
        delivered = summary['customer_delivery_liters']
        if summary['produced_liters'] <= 0:
            return cls(None, delivered)
        return cls(max(summary['remaining_liters'] + delivered, Decimal('0')), delivered)

    @classmethod
    def locked_on(cls, tenant_id: int, day: date) -> 'DeliverableMilk':
        """Held until the caller commits: whoever else allocates this day's milk with the same lock waits."""
        MilkDispositionRepository.lock_saleable_production(tenant_id=tenant_id, disposition_date=day)
        return cls.on(tenant_id, day)

    def is_exceeded_by(self, more: Decimal) -> bool:
        return self.available is not None and self.delivered + more > self.available
