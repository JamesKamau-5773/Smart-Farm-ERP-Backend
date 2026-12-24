"""Whether a posted ledger entry may be corrected, and what the corrected values are. No persistence."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from app.models.finance import CostClass, Transaction, TransactionCategory, TransactionStatus, TransactionType
from app.services import ledger_category_policy
from app.services.request_values import ValueRefused, parse_day
from app.utils.clock import to_farm_date


@dataclass(frozen=True)
class Correction:
    reason: str
    category: TransactionCategory
    cost_class: Optional[CostClass]
    amount: Decimal


@dataclass(frozen=True)
class PaymentCorrection:
    reason: str
    amount: Decimal
    day: Optional[date]             # the right day (Nairobi); None keeps the original's
    reference_code: Optional[str]   # a new reference; None when unchanged, which the replacement keeps


class LedgerCorrectionPolicy:
    @staticmethod
    def decide(original: Optional[Transaction], *, void_reason, category=None, cost_class=None, amount=None) -> Correction:
        """Raises ValueError with a user-facing message when the correction isn't allowed."""
        reason = LedgerCorrectionPolicy._reason(void_reason)
        LedgerCorrectionPolicy._check_correctable(original)
        replacement_category = LedgerCorrectionPolicy._category(original, category)
        replacement_amount = LedgerCorrectionPolicy._amount(original, amount)
        return Correction(
            reason=reason,
            category=replacement_category,
            cost_class=LedgerCorrectionPolicy._cost_class(original, replacement_category, cost_class),
            amount=replacement_amount,
        )

    @staticmethod
    def decide_payment(original: Optional[Transaction], *, void_reason, amount=None, day=None, reference_code=None,
                       category=None, cost_class=None) -> PaymentCorrection:
        """A buyer's payment entered wrongly: its right amount, day or reference. Raises ValueError when refused."""
        reason = LedgerCorrectionPolicy._reason(void_reason)
        LedgerCorrectionPolicy.check_payment_correctable(original)
        if category not in (None, '', original.category.value) or cost_class not in (None, ''):
            raise ValueError('A payment keeps its category; only its amount, date or reference can be corrected.')
        correction = PaymentCorrection(
            reason=reason,
            amount=LedgerCorrectionPolicy._amount(original, amount),
            day=LedgerCorrectionPolicy._payment_day(original, day),
            reference_code=LedgerCorrectionPolicy._payment_reference(original, reference_code),
        )
        if correction.amount == original.amount and correction.day is None and correction.reference_code is None:
            raise ValueError('Nothing to correct: give the right amount, date or reference. '
                             'A payment that never happened is cancelled instead.')
        return correction

    @staticmethod
    def decide_payment_cancel(original: Optional[Transaction], *, void_reason) -> str:
        """The reason a payment that never happened is cancelled. Raises ValueError when refused."""
        reason = LedgerCorrectionPolicy._reason(void_reason)
        LedgerCorrectionPolicy.check_payment_correctable(original)
        return reason

    @staticmethod
    def check_payment_correctable(original: Optional[Transaction]) -> None:
        """Only a posted payment from a buyer of the Buyers page, whose balance it lowered by its amount."""
        if original is None:
            raise ValueError('Transaction not found.')
        if original.transaction_type != TransactionType.PAYMENT:
            raise ValueError('Only a payment can be corrected to another date or reference, or cancelled.')
        if original.status != TransactionStatus.POSTED.value:
            raise ValueError('Only posted transactions can be voided and replaced.')
        if original.correction_replacement is not None:
            raise ValueError('This transaction has already been corrected.')
        # A payment spread over Buyers-ledger sales (or naming no buyer) cannot be undone through one balance.
        if original.customer_id is None or original.buyer_id is not None or original.payment_allocations:
            raise ValueError("This payment is not on a buyer's balance, so it cannot be corrected here.")

    @staticmethod
    def _reason(void_reason) -> str:
        reason = str(void_reason or '').strip()
        if not reason:
            raise ValueError('void_reason is required.')
        return reason[:255]

    @staticmethod
    def _payment_day(original: Transaction, value) -> Optional[date]:
        if value in (None, ''):
            return None
        try:
            day = parse_day(value)
        except ValueRefused as refused:
            if refused.reason == 'in_future':
                raise ValueError('date cannot be in the future.') from refused
            raise ValueError('date must be a past or present day, as YYYY-MM-DD.') from refused
        return None if day == to_farm_date(original.timestamp) else day

    @staticmethod
    def _payment_reference(original: Transaction, value) -> Optional[str]:
        if value is not None and not isinstance(value, str):
            raise ValueError('reference_code must be text.')
        reference = (value or '').strip() or None
        if reference is not None and len(reference) > Transaction.__table__.c.reference_code.type.length:
            raise ValueError('reference_code is too long.')
        return None if reference == original.reference_code else reference

    @staticmethod
    def _check_correctable(original: Optional[Transaction]) -> None:
        if original is None:
            raise ValueError('Transaction not found.')
        if original.transaction_type not in (TransactionType.EXPENSE, TransactionType.REVENUE):
            raise ValueError('Only income and expense entries can be corrected here.')
        if original.status != TransactionStatus.POSTED.value:
            raise ValueError('Only posted transactions can be voided and replaced.')
        if original.correction_replacement is not None:
            raise ValueError('This transaction has already been corrected.')
        if original.transaction_type == TransactionType.REVENUE and (original.customer_id is not None or original.buyer_id is not None):
            raise ValueError('Income linked to a customer or buyer account is corrected through that account, not here.')

    @staticmethod
    def check_convertible_to_payment(original: Optional[Transaction]) -> None:
        """Raises ValueError unless it is posted income that names a buyer of the Buyers page."""
        if original is None:
            raise ValueError('Transaction not found.')
        if original.transaction_type != TransactionType.REVENUE or original.customer_id is None or original.buyer_id is not None:
            raise ValueError('Only customer-linked revenue transactions can be reclassified as customer payments.')
        if original.status != TransactionStatus.POSTED.value:
            raise ValueError('Only posted transactions can be reclassified.')

    @staticmethod
    def _category(original: Transaction, value) -> TransactionCategory:
        try:
            category = TransactionCategory(value) if value else original.category
        except ValueError as exc:
            raise ValueError('Invalid replacement category.') from exc
        # The original category is always allowed, so an entry posted by a workflow (e.g. AI Service) can keep it.
        allowed = set(ledger_category_policy.categories_for(original.transaction_type)) | {original.category}
        if category not in allowed:
            kind = 'an expense' if original.transaction_type == TransactionType.EXPENSE else 'an income'
            raise ValueError(f'Replacement category must be valid for {kind} entry.')
        return category

    @staticmethod
    def _cost_class(original: Transaction, category: TransactionCategory, value) -> Optional[CostClass]:
        if original.transaction_type != TransactionType.EXPENSE:
            if value:
                raise ValueError('cost_class is only valid for expense entries.')
            return None
        try:
            return CostClass(value) if value else ledger_category_policy.default_cost_class(category)
        except ValueError as exc:
            raise ValueError('Invalid replacement cost_class.') from exc

    @staticmethod
    def _amount(original: Transaction, value) -> Decimal:
        if value in (None, ''):
            return Decimal(original.amount)
        try:
            amount = Decimal(str(value)).quantize(Decimal('0.01'))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError('amount must be a number.')
        if not amount.is_finite() or amount <= 0:
            raise ValueError('amount must be greater than 0.')
        if amount != original.amount:
            lock_reason = LedgerCorrectionPolicy.amount_lock_reason(original)
            if lock_reason:
                raise ValueError(lock_reason)
        return amount

    @staticmethod
    def amount_lock_reason(original: Transaction) -> Optional[str]:
        """Why a correction must keep this entry's amount, or None when the amount may change."""
        # Entries that mirror another record keep their amount; it is corrected at the source.
        if original.animal_cost_allocations:
            return 'This expense is split across animals. Void it and record it again to change the amount.'
        if original.source_document_type or (original.reference_code or '').startswith('PAYROLL-'):
            return 'This entry was posted automatically (stock, payroll or advances). Correct the amount at its source.'
        return None
