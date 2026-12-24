"""What has to be confirmed before deliveries are saved: a second delivery to a buyer that day, and more
milk than the farm has. The one rule for a single delivery, an edit and a bulk batch.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from app.models.finance import Customer, Delivery
from app.services.deliverable_milk import DeliverableMilk
from app.services.delivered_day import DeliveredDay
from app.utils.api_errors import ApiError, ErrorCode

REPEAT, OVER_AVAILABLE = 'repeat', 'over_available'
CONFIRM_REPEAT, CONFIRM_OVER_AVAILABLE = 'confirm_repeat', 'confirm_over_available'


def is_confirmed(data: dict, field_name: str) -> bool:
    """Only a JSON true confirms."""
    return data.get(field_name) is True


@dataclass(frozen=True)
class ProposedDelivery:
    customer: Customer
    liters: Decimal
    repeat_confirmed: bool


def ask_first(tenant_id: int, day: date, proposed: list[ProposedDelivery], *, over_available_confirmed: bool,
              replaces: Optional[Delivery] = None) -> None:
    """Raises CONFIRMATION_REQUIRED with everything still to be confirmed, in one answer.

    The caller holds the locks on the buyers, so a request that waited for another sees what it saved.
    ``replaces``: the saved delivery that is being edited, unchanged so far; it does not count against itself.
    """
    milk = DeliverableMilk.locked_on(tenant_id, day)
    delivered = DeliveredDay.on(tenant_id, day, without=replaces)
    repeats = [{
        'customer_id': delivery.customer.id,
        'name': delivery.customer.name,
        'already_liters': delivered.liters_to(delivery.customer.id),
        'already_delivered': delivered.listed(delivery.customer.id),
    } for delivery in proposed if delivered.has(delivery.customer.id) and not delivery.repeat_confirmed]
    more = sum(delivery.liters for delivery in proposed)
    if replaces is not None and replaces.date == day:
        more -= replaces.liters_delivered
    over = None
    if milk.is_exceeded_by(more) and not over_available_confirmed:
        over = {'available_liters': float(milk.available), 'day_liters': float(milk.delivered + more)}
    reasons = [reason for reason, found in ((REPEAT, repeats), (OVER_AVAILABLE, over)) if found]
    if reasons:
        raise ApiError(ErrorCode.CONFIRMATION_REQUIRED, 'Nothing was saved yet. Confirm these deliveries first.', 409,
                       details={'reasons': reasons, REPEAT: repeats, OVER_AVAILABLE: over})
