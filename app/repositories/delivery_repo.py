from __future__ import annotations

from datetime import date

from app.models.finance import Delivery


class DeliveryRepository:
    @staticmethod
    def on_day(tenant_id: int, day: date) -> list[Delivery]:
        """Every delivery of the farm that day, however it was logged, in the order saved."""
        return Delivery.query.filter_by(tenant_id=tenant_id, date=day).order_by(Delivery.id).all()
