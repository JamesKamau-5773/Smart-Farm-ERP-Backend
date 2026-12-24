"""The deliveries a farm already has on one day, by buyer."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Optional

from app.models.finance import Delivery
from app.repositories.delivery_repo import DeliveryRepository


class DeliveredDay:
    def __init__(self, deliveries: list[Delivery]):
        self._by_customer = defaultdict(list)
        for delivery in deliveries:
            self._by_customer[delivery.customer_id].append(delivery)

    @classmethod
    def on(cls, tenant_id: int, day: date, *, without: Optional[Delivery] = None) -> 'DeliveredDay':
        return cls([delivery for delivery in DeliveryRepository.on_day(tenant_id, day) if delivery is not without])

    def has(self, customer_id: int) -> bool:
        return customer_id in self._by_customer

    def liters_to(self, customer_id: int) -> float:
        return float(sum(delivery.liters_delivered for delivery in self._by_customer.get(customer_id, [])))

    def listed(self, customer_id: int) -> list[dict]:
        return [{'id': delivery.id, 'liters': float(delivery.liters_delivered)}
                for delivery in self._by_customer.get(customer_id, [])]
