"""What the delivery forms show before anything is saved: the day's milk, and each buyer's usual litres
and deliveries that day. The same for one buyer and for all of them."""
from __future__ import annotations

from datetime import date

from app.models.finance import Customer
from app.repositories.customer_repo import CustomerRepository
from app.services.deliverable_milk import DeliverableMilk
from app.services.delivered_day import DeliveredDay
from app.services.request_values import parse_day_or_refuse, parse_id_or_refuse
from app.utils.api_errors import ApiError, ErrorCode


class DeliveryForm:
    @classmethod
    def for_all(cls, tenant_id: int, raw_day) -> dict:
        day = parse_day_or_refuse(raw_day, 'date')
        delivered = DeliveredDay.on(tenant_id, day)
        return {**cls._milk(tenant_id, day),
                'buyers': [cls._buyer(customer, delivered) for customer in CustomerRepository.list_active(tenant_id)]}

    @classmethod
    def for_one(cls, tenant_id: int, raw_customer_id, raw_day) -> dict:
        """Any of the farm's buyers and any day, as the single route accepts."""
        customer_id = parse_id_or_refuse(raw_customer_id, 'customer_id')
        day = parse_day_or_refuse(raw_day, 'date', future_allowed=True)
        customer = CustomerRepository.get(customer_id, tenant_id)
        if customer is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Customer not found.', 404)
        return {**cls._milk(tenant_id, day), 'buyer': cls._buyer(customer, DeliveredDay.on(tenant_id, day))}

    @staticmethod
    def _milk(tenant_id: int, day: date) -> dict:
        milk = DeliverableMilk.on(tenant_id, day)
        return {
            'date': day.isoformat(),
            'available_liters': None if milk.available is None else float(milk.available),
            'delivered_liters': float(milk.delivered),
        }

    @staticmethod
    def _buyer(customer: Customer, delivered: DeliveredDay) -> dict:
        return {
            'customer_id': customer.id,
            'name': customer.name,
            'usual_liters': float(customer.daily_contract_liters or 0) or None,
            'already_delivered': delivered.listed(customer.id),
        }
