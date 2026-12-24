"""Correcting a buyer's balance: one more ledger entry that says who and why. Nothing saved before is touched, so a wrong
adjustment is corrected with another one."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from app.models.finance import (
    AdjustmentReason, Customer, Transaction, TransactionAuditLog, TransactionCategory, TransactionStatus, TransactionType,
)
from app.repositories.customer_repo import CustomerRepository
from app.repositories.ledger_repo import TransactionAuditLogRepository, TransactionRepository
from app.services.balance_adjustment_request import BalanceAdjustment, parse_change, refusal
from app.services.balance_adjustment_view import describe
from app.services.request_values import TOO_LARGE
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_timestamp_for, utc_now


class BalanceAdjustmentService:
    @classmethod
    def post(cls, *, tenant_id: int, farm_id: Optional[int], customer_id: int, data, user_id: int,
             ip_address: Optional[str] = None) -> tuple[Customer, Transaction]:
        """The caller commits."""
        adjustment = BalanceAdjustment.parse(data)
        customer = cls._found(CustomerRepository.lock_many([customer_id], tenant_id).get(customer_id))
        before = Decimal(customer.account_balance or 0)
        after = cls.balance_after(before, adjustment.amount)

        entry = TransactionRepository.stage(cls._entry(customer, adjustment, farm_id=farm_id, user_id=user_id))
        customer.account_balance = after
        TransactionAuditLogRepository.stage(TransactionAuditLog(
            tenant_id=tenant_id, transaction_id=entry.id, action='BALANCE_ADJUSTED', performed_by=user_id, ip_address=ip_address,
            details={'reason': adjustment.reason.value, 'note': adjustment.note, 'amount': str(adjustment.amount),
                     'previous_balance': f'{before:.2f}', 'new_balance': f'{after:.2f}'},
        ))
        return customer, entry

    @classmethod
    def preview(cls, *, tenant_id: int, customer_id: int, data) -> dict:
        """The balance now and after this change, by the rule ``post`` saves with. Saves nothing."""
        amount = parse_change(data)
        customer = cls._found(CustomerRepository.get(customer_id, tenant_id))
        before = Decimal(customer.account_balance or 0)
        after = cls.balance_after(before, amount)
        return {'customer_id': customer.id, 'amount': float(amount), 'direction': 'more' if amount > 0 else 'less',
                'current_balance': float(before), 'new_balance': float(after)}

    @staticmethod
    def balance_after(before: Decimal, amount: Decimal) -> Decimal:
        after = before + amount
        if abs(after) >= TOO_LARGE:
            raise refusal({'amount': 'too_large'})
        return after

    @staticmethod
    def _found(customer: Optional[Customer]) -> Customer:
        if customer is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Customer not found.', 404)
        return customer

    @staticmethod
    def _entry(customer: Customer, adjustment: BalanceAdjustment, *, farm_id, user_id) -> Transaction:
        """More owed is a DEBIT on the buyer's account, less a CREDIT, as for deliveries and their corrections."""
        now = utc_now()
        return Transaction(
            tenant_id=customer.tenant_id,
            farm_id=farm_id,
            customer_id=customer.id,
            transaction_type=TransactionType.DEBIT if adjustment.amount > 0 else TransactionType.CREDIT,
            category=TransactionCategory.OPENING_BALANCE if adjustment.reason is AdjustmentReason.OPENING_BALANCE
            else TransactionCategory.OTHER,
            amount=abs(adjustment.amount),
            adjustment_reason=adjustment.reason.value,
            adjustment_note=adjustment.note,
            description=describe(adjustment.reason.value, adjustment.note),
            timestamp=farm_timestamp_for(adjustment.day, now),
            recorded_by=user_id,
            status=TransactionStatus.POSTED.value,
            posted_at=now,
            posted_by=user_id,
        )
