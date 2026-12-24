"""Saving one milk delivery: its price, its ledger entry and the buyer's balance.

The single route and the bulk route both save through here, so a delivery is the same however it was
logged. Which deliveries are accepted is for the caller to decide, before this.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from app import db
from app.models.finance import Customer, Delivery, Transaction, TransactionCategory, TransactionType
from app.services.request_values import CENT, TOO_LARGE
from app.utils.clock import utc_now


@dataclass(frozen=True)
class DeliveryPrice:
    """What a delivery costs the buyer, at the rate agreed with them now."""
    liters: Decimal
    personal_liters: Decimal
    billable_liters: Decimal
    rate: Decimal
    total: Decimal

    @classmethod
    def of(cls, customer: Customer, liters: Decimal, personal_liters: Decimal = Decimal('0')) -> 'DeliveryPrice':
        """With no rate (the farm's own "Home") nothing is billed: all of it is personal consumption, the
        only form in which the app and the database accept such a delivery."""
        rate = customer.agreed_rate_per_liter or Decimal('0.0')
        if rate <= 0:
            personal_liters = liters
        billable = liters - personal_liters
        return cls(liters, personal_liters, billable, rate, billable * rate)


class DeliveryService:
    @staticmethod
    def balance_after(customer: Customer, price: DeliveryPrice) -> Decimal:
        return (customer.account_balance or Decimal('0.0')) + price.total

    @classmethod
    def problem_with(cls, customer: Customer, price: DeliveryPrice) -> Optional[str]:
        """Why this price cannot be stored exactly as it is, or None."""
        if max(price.total, abs(cls.balance_after(customer, price))) >= TOO_LARGE:
            return 'too_large'
        return 'amount_not_exact' if price.total != price.total.quantize(CENT) else None

    @classmethod
    def record(cls, customer: Customer, price: DeliveryPrice, *, day: date, notes, user_id,
               recorded_at: Optional[datetime] = None, farm_id: Optional[int] = None) -> Delivery:
        """The caller holds the lock on ``customer`` and commits. ``recorded_at``: when it was entered, now
        unless given. ``farm_id``: the session's farm; without it the ledger entry gets the account's only farm
        (app/services/ledger_farm.py), and nothing is saved when that cannot be decided."""
        delivery = Delivery(
            tenant_id=customer.tenant_id, customer_id=customer.id, date=day,
            liters_delivered=price.liters, personal_consumption_liters=price.personal_liters,
            billable_liters=price.billable_liters, price_per_liter=price.rate,
            total_price=price.total, notes=notes,
        )
        db.session.add(delivery)
        # The customer owes the money, so it is a DEBIT.
        db.session.add(Transaction(
            tenant_id=customer.tenant_id,
            farm_id=farm_id,
            customer_id=customer.id,
            transaction_type=TransactionType.DEBIT,
            category=TransactionCategory.MILK_SALE,
            amount=price.total,
            description=f"Milk delivery on {day.isoformat()} "
                        f"({price.liters}L delivered, {price.billable_liters}L billed)",
            timestamp=recorded_at or utc_now(),
            recorded_by=user_id,
        ))
        customer.account_balance = cls.balance_after(customer, price)
        return delivery
