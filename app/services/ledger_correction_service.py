"""Auditable corrections to posted ledger entries: the original is voided, never edited or deleted."""

from __future__ import annotations

from decimal import Decimal

from app.models.finance import Transaction, TransactionCategory, TransactionStatus, TransactionType
from app.repositories.customer_repo import CustomerRepository
from app.repositories.ledger_repo import TransactionRepository
from app.services import ledger_correction_record as correction_record
from app.services.ledger_correction_policy import Correction, LedgerCorrectionPolicy
from app.services.transaction_attachment_service import TransactionAttachmentService
from app.services.payment_correction_service import PaymentCorrectionService
from app.services.payment_service import PaymentService
from app.services.receipt_service import ReceiptService
from app.utils.clock import utc_now


class LedgerCorrectionService:
    """Corrects posted ledger entries without deleting history: the original is voided and a linked replacement posted."""

    @classmethod
    def void_and_replace_expense(cls, **kwargs) -> tuple[Transaction, Transaction]:
        """Kept for existing callers; corrections now cover income too."""
        return cls.void_and_replace(**kwargs)

    @classmethod
    def void_and_replace(
        cls,
        *,
        tenant_id: int,
        transaction_id: int,
        void_reason: str,
        corrected_by: int | None,
        category: str | None = None,
        cost_class: str | None = None,
        amount=None,
        ip_address: str | None = None,
        day=None,
        reference_code=None,
    ) -> tuple[Transaction, Transaction]:
        """Voids one posted entry and posts its corrected replacement. The caller commits.

        A buyer's payment is corrected by PaymentCorrectionService (its balance and receipt follow); ``day`` and
        ``reference_code`` are only for payments."""
        original = TransactionRepository.get_for_tenant(transaction_id, tenant_id, for_update=True)
        if original is not None and original.transaction_type == TransactionType.PAYMENT:
            return PaymentCorrectionService.replace(
                original, void_reason=void_reason, corrected_by=corrected_by, amount=amount, day=day,
                reference_code=reference_code, category=category, cost_class=cost_class, ip_address=ip_address)
        if day not in (None, '') or reference_code not in (None, ''):
            raise ValueError('Only a payment can be corrected to another date or reference.')
        correction = LedgerCorrectionPolicy.decide(
            original, void_reason=void_reason, category=category, cost_class=cost_class, amount=amount,
        )
        now = utc_now()
        correction_record.void(original, reason=correction.reason, voided_by=corrected_by, now=now)
        replacement = TransactionRepository.stage(cls._replacement(original, correction, corrected_by=corrected_by, now=now))
        TransactionAttachmentService.stage_copies(original, replacement)
        if original.transaction_type == TransactionType.REVENUE:
            cls._reissue_receipt(original, replacement, corrected_by=corrected_by, ip_address=ip_address)
        correction_record.stage_replacement_audit(original, replacement, corrected_by=corrected_by, ip_address=ip_address)
        return original, replacement

    @staticmethod
    def _replacement(original: Transaction, correction: Correction, *, corrected_by, now) -> Transaction:
        return Transaction(
            tenant_id=original.tenant_id,
            farm_id=original.farm_id,
            transaction_type=original.transaction_type,
            category=correction.category,
            income_category=original.income_category,
            amount=correction.amount,
            item_name=original.item_name,
            quantity=original.quantity,
            cost_class=correction.cost_class,
            description=original.description,
            counterparty_name=original.counterparty_name,
            payment_method=original.payment_method,
            timestamp=original.timestamp,
            source_document_type=original.source_document_type,
            source_document_id=original.source_document_id,
            recorded_by=corrected_by,
            status=TransactionStatus.POSTED.value,
            posted_at=now,
            posted_by=corrected_by,
            corrected_from_transaction_id=original.id,
        )

    @staticmethod
    def _reissue_receipt(original: Transaction, replacement: Transaction, *, corrected_by, ip_address) -> None:
        """The customer-facing receipt must match the corrected amount."""
        if original.receipt is not None:
            ReceiptService.void(original.receipt, reason=f'Ledger correction: {original.void_reason}',
                                voided_by=corrected_by, ip_address=ip_address)
        ReceiptService.issue(replacement, issued_by=corrected_by, farm_id=original.farm_id, ip_address=ip_address)

    @classmethod
    def reclassify_customer_revenue_as_payment(
        cls,
        *,
        tenant_id: int,
        transaction_id: int,
        payment_reference: str | None,
        corrected_by: int | None = None,
        ip_address: str | None = None,
    ) -> tuple[Transaction, Transaction]:
        """Voids income that names a buyer and posts it as that buyer's payment, which lowers the balance. The caller commits."""
        original = TransactionRepository.get_for_tenant(transaction_id, tenant_id, for_update=True)
        LedgerCorrectionPolicy.check_convertible_to_payment(original)
        # As in a payment correction: a reference sent wins, else the entry's own M-Pesa code moves to the payment
        # (voiding the entry, staged first, releases it: a reference is used once among entries not voided).
        reference = PaymentService.checked_reference(payment_reference or original.reference_code, original.payment_method)
        customer = CustomerRepository.lock_many([original.customer_id], tenant_id).get(original.customer_id)
        if customer is None:
            raise ValueError('Customer not found for this transaction.')

        correction_record.void(original, reason='Recorded again as a payment from the buyer.', voided_by=corrected_by, now=utc_now())
        if original.receipt is not None:
            ReceiptService.void(original.receipt, reason='Reclassified as a customer payment.', voided_by=corrected_by,
                                ip_address=ip_address)
        recorded_by = corrected_by or original.recorded_by
        replacement = PaymentService.create_payment_transaction(
            tenant_id=tenant_id,
            farm_id=original.farm_id,
            customer_id=customer.id,
            amount=original.amount,
            category=TransactionCategory.PAYMENT,
            reference_code=reference,
            recorded_by=recorded_by,
            description=f'Correction of ledger transaction #{original.id}: {original.description or "Customer payment"}',
            payment_method=original.payment_method,
            timestamp=original.timestamp,
        )
        replacement.corrected_from_transaction_id = original.id
        TransactionRepository.stage(replacement)
        TransactionAttachmentService.stage_copies(original, replacement)
        customer.account_balance = Decimal(customer.account_balance or 0) - replacement.amount
        ReceiptService.issue(replacement, issued_by=recorded_by, farm_id=original.farm_id, ip_address=ip_address,
                             balance_after=customer.account_balance, note=original.description)
        correction_record.stage_replacement_audit(original, replacement, corrected_by=corrected_by, ip_address=ip_address)
        return original, replacement
