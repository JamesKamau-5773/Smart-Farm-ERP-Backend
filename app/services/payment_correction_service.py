"""Correcting or cancelling a buyer's payment that was entered wrongly.

The payment is voided, never edited or deleted. A correction posts a linked replacement with the right amount, day or
reference; a cancellation posts nothing. The buyer's balance and the receipt follow, and income counts only the posted
entry (app/services/ledger_classification.py). The rules are LedgerCorrectionPolicy's.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from app.models.finance import Customer, ReceiptStatus, Transaction, TransactionCategory
from app.repositories.customer_repo import CustomerRepository
from app.repositories.ledger_repo import TransactionRepository
from app.services import ledger_correction_record as correction_record
from app.services.ledger_correction_policy import LedgerCorrectionPolicy, PaymentCorrection
from app.services.payment_service import PaymentService
from app.services.receipt_service import ReceiptService
from app.services.transaction_attachment_service import TransactionAttachmentService
from app.utils.clock import farm_timestamp_for, to_farm_date, utc_now


class PaymentCorrectionService:
    @classmethod
    def replace(cls, original: Transaction, *, void_reason, corrected_by: Optional[int], amount=None, day=None,
                reference_code=None, category=None, cost_class=None,
                ip_address: Optional[str] = None) -> tuple[Transaction, Transaction]:
        """``original`` is locked by the caller, who commits."""
        correction = LedgerCorrectionPolicy.decide_payment(
            original, void_reason=void_reason, amount=amount, day=day, reference_code=reference_code,
            category=category, cost_class=cost_class)
        customer = cls._locked_customer(original)
        now = utc_now()
        cls._void(original, correction.reason, voided_by=corrected_by, now=now, ip_address=ip_address)
        replacement = cls._replacement(original, correction, corrected_by=corrected_by, now=now)
        TransactionAttachmentService.stage_copies(original, replacement)
        customer.account_balance = Decimal(customer.account_balance or 0) + original.amount - replacement.amount
        ReceiptService.issue(replacement, issued_by=corrected_by, farm_id=replacement.farm_id, ip_address=ip_address,
                             balance_after=customer.account_balance, note=original.description)
        correction_record.stage_replacement_audit(original, replacement, corrected_by=corrected_by, ip_address=ip_address, extra={
            'previous_date': str(to_farm_date(original.timestamp)), 'replacement_date': str(to_farm_date(replacement.timestamp)),
            'previous_reference': original.reference_code, 'replacement_reference': replacement.reference_code,
            'new_balance': f'{customer.account_balance:.2f}',
        })
        return original, replacement

    @classmethod
    def cancel(cls, *, tenant_id: int, transaction_id: int, void_reason, cancelled_by: Optional[int],
               ip_address: Optional[str] = None) -> tuple[Transaction, Customer]:
        """A payment that never happened: voided, and the buyer owes its amount again. The caller commits."""
        original = TransactionRepository.get_for_tenant(transaction_id, tenant_id, for_update=True)
        reason = LedgerCorrectionPolicy.decide_payment_cancel(original, void_reason=void_reason)
        customer = cls._locked_customer(original)
        before = Decimal(customer.account_balance or 0)
        cls._void(original, reason, voided_by=cancelled_by, now=utc_now(), ip_address=ip_address)
        customer.account_balance = before + original.amount
        correction_record.stage_void_audit(original, voided_by=cancelled_by, ip_address=ip_address, details={
            'previous_balance': f'{before:.2f}', 'new_balance': f'{customer.account_balance:.2f}'})
        return original, customer

    @staticmethod
    def _locked_customer(original: Transaction) -> Customer:
        customer = CustomerRepository.lock_many([original.customer_id], original.tenant_id).get(original.customer_id)
        if customer is None:
            raise ValueError('Customer not found for this transaction.')
        return customer

    @staticmethod
    def _void(original: Transaction, reason: str, *, voided_by, now, ip_address) -> None:
        correction_record.void(original, reason=reason, voided_by=voided_by, now=now)
        if original.receipt is not None and original.receipt.status != ReceiptStatus.VOIDED.value:
            ReceiptService.void(original.receipt, reason=f'Payment corrected: {reason}', voided_by=voided_by,
                                ip_address=ip_address)

    @staticmethod
    def _replacement(original: Transaction, correction: PaymentCorrection, *, corrected_by, now) -> Transaction:
        # Voiding the original (staged before this) releases its reference, so an unchanged M-Pesa code moves to the
        # replacement: a reference is used once among entries that are not voided.
        replacement = PaymentService.create_payment_transaction(
            tenant_id=original.tenant_id,
            farm_id=original.farm_id,
            customer_id=original.customer_id,
            amount=correction.amount,
            category=original.category,
            income_category=TransactionCategory(original.income_category) if original.income_category else None,
            reference_code=correction.reference_code or original.reference_code,
            recorded_by=corrected_by,
            description=original.description,
            payment_method=original.payment_method,
            timestamp=farm_timestamp_for(correction.day, now) if correction.day else original.timestamp,
            posted_at=now,
        )
        replacement.corrected_from_transaction_id = original.id
        return TransactionRepository.stage(replacement)
