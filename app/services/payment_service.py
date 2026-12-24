from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app import db
from app.models.finance import Customer, Transaction, TransactionCategory, TransactionType
from app.models.finance import TransactionStatus
from app.repositories.ledger_repo import TransactionRepository
from app.services.receipt_service import ReceiptService
from app.utils.clock import utc_now


class PaymentService:
    """Owns payment validation, receipt creation, and customer balance updates."""

    @staticmethod
    def create_payment_transaction(
        *,
        tenant_id: int,
        amount,
        category: TransactionCategory,
        income_category: TransactionCategory | None = None,
        customer_id: int | None = None,
        buyer_id: int | None = None,
        reference_code: str | None = None,
        recorded_by: int | None = None,
        description: str | None = None,
        payment_method: str | None = None,
        timestamp: datetime | None = None,
        farm_id: int | None = None,
        posted_at: datetime | None = None,
    ) -> Transaction:
        """A posted payment. ``posted_at`` defaults to now; it is set only when recording history."""
        try:
            payment_amount = Decimal(str(amount))
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError('amount must be a valid number') from exc

        reference_code = str(reference_code or '').strip() or None
        if payment_amount <= 0:
            raise ValueError('amount must be greater than 0')
        if (customer_id is None) == (buyer_id is None):
            raise ValueError('payment must identify exactly one customer or buyer')
        if category not in (TransactionCategory.PAYMENT, TransactionCategory.BUYER_PAYMENT):
            raise ValueError('invalid payment category')
        if reference_code and TransactionRepository.reference_in_use(tenant_id, reference_code):
            raise ValueError('reference_code has already been recorded')

        posted_at = posted_at or utc_now()
        transaction = Transaction(
            tenant_id=tenant_id,
            farm_id=farm_id,
            customer_id=customer_id,
            buyer_id=buyer_id,
            transaction_type=TransactionType.PAYMENT,
            category=category,
            income_category=income_category.value if income_category else None,
            amount=payment_amount,
            description=description,
            payment_method=str(payment_method or '').strip()[:30] or None,
            reference_code=reference_code,
            timestamp=timestamp or posted_at,
            recorded_by=recorded_by,
            status=TransactionStatus.POSTED.value,
            posted_at=posted_at,
            posted_by=recorded_by,
        )
        db.session.add(transaction)
        return transaction

    @staticmethod
    def checked_reference(reference_code, payment_method) -> str | None:
        """The payment's reference; only cash may go without one."""
        reference = str(reference_code or '').strip() or None
        if reference is None and str(payment_method or '').strip().lower() != 'cash':
            raise ValueError('reference_code is required')
        return reference

    @staticmethod
    def record_customer_payment(
        *,
        tenant_id: int,
        customer_id: int,
        amount,
        reference_code: str,
        income_category: TransactionCategory | None = None,
        recorded_by: int | None = None,
        description: str | None = None,
        payment_method: str | None = None,
        timestamp: datetime | None = None,
    ) -> tuple[Customer, Transaction]:
        normalized_reference = PaymentService.checked_reference(reference_code, payment_method)

        customer = Customer.query.filter_by(
            id=customer_id,
            tenant_id=tenant_id,
        ).with_for_update().first()
        if not customer:
            raise ValueError('Customer not found for this tenant')

        transaction = PaymentService.create_payment_transaction(
            tenant_id=tenant_id,
            customer_id=customer.id,
            amount=amount,
            category=TransactionCategory.PAYMENT,
            income_category=income_category,
            reference_code=normalized_reference,
            recorded_by=recorded_by,
            description=description or f'Payment from {customer.name}',
            payment_method=payment_method,
            timestamp=timestamp,
        )
        db.session.flush()
        try:
            customer.account_balance = Decimal(customer.account_balance or 0) - transaction.amount
            ReceiptService.issue(transaction, issued_by=recorded_by, balance_after=customer.account_balance,
                                 note=description)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        return customer, transaction
