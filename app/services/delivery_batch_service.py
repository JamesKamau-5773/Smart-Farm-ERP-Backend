"""Several buyers' deliveries of one day, saved together or not at all.

Each is saved by DeliveryService and asked about by delivery_confirmation, as the single route does. What is
only here: refusing the whole batch for one bad row, and the answer for several deliveries.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app import db
from app.models.finance import Customer, Delivery
from app.repositories.customer_repo import CustomerRepository
from app.services.customer_archive_service import ARCHIVED_REASON, CustomerArchive
from app.services.delivery_batch_request import BatchRequest
from app.services.delivery_confirmation import ProposedDelivery, ask_first
from app.services.delivery_service import DeliveryPrice, DeliveryService
from app.utils.api_errors import ApiError, ErrorCode


class DeliveryBatchService:
    @classmethod
    def save(cls, tenant_id: int, data, user_id, farm_id: Optional[int] = None) -> dict:
        batch = BatchRequest.parse(data)
        try:
            customers = CustomerRepository.lock_many(batch.customer_ids, tenant_id)
            prices = cls._price(batch, customers)
            batch.raise_if_refused()
            ask_first(tenant_id, batch.day,
                      [ProposedDelivery(customers[row.customer_id], row.liters, row.confirm_repeat) for row in batch.rows],
                      over_available_confirmed=batch.confirm_over_available)
            saved = [DeliveryService.record(customers[row.customer_id], prices[row.customer_id],
                                            day=batch.day, notes='', user_id=user_id, farm_id=farm_id)
                     for row in batch.rows]
            db.session.flush()
            answer = cls._answer(batch.day, saved, customers)
            db.session.commit()
            return answer
        except IntegrityError:
            db.session.rollback()
            raise ApiError(ErrorCode.CONFLICT, 'Database integrity error.', 409)
        except Exception:
            db.session.rollback()
            raise

    @classmethod
    def _price(cls, batch: BatchRequest, customers: dict[int, Customer]) -> dict[int, DeliveryPrice]:
        """The price of each row, adding to ``batch.problems`` what only the buyer's record can tell."""
        for customer_id in sorted(batch.customer_ids):
            customer = customers.get(customer_id)
            if customer is None:
                batch.refuse(customer_id, 'customer_id', 'not_found')
            elif CustomerArchive.is_archived(customer):
                batch.refuse(customer_id, 'customer_id', ARCHIVED_REASON)
        prices = {}
        for row in batch.rows:
            if row.customer_id not in customers:
                continue
            price = prices[row.customer_id] = DeliveryPrice.of(customers[row.customer_id], row.liters)
            problem = DeliveryService.problem_with(customers[row.customer_id], price)
            if problem:
                batch.refuse(row.customer_id, 'liters', problem)
        return prices

    @staticmethod
    def _answer(day: date, saved: list[Delivery], customers: dict[int, Customer]) -> dict:
        return {
            'delivery_date': day.isoformat(),
            'deliveries': [{
                'id': delivery.id,
                'customer_id': delivery.customer_id,
                'name': customers[delivery.customer_id].name,
                'liters': float(delivery.liters_delivered),
                'amount': float(delivery.total_price),
                'new_balance': float(customers[delivery.customer_id].account_balance),
            } for delivery in saved],
            'totals': {
                'deliveries': len(saved),
                'liters': float(sum(delivery.liters_delivered for delivery in saved)),
                'amount': float(sum(delivery.total_price for delivery in saved)),
            },
        }
