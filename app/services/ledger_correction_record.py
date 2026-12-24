"""How a correction is written down, whatever was corrected: the original is voided (who, when, why) and both
entries get an audit row. Nothing is deleted or edited beyond the void fields."""
from __future__ import annotations

from typing import Optional

from app.models.finance import Transaction, TransactionAuditLog, TransactionStatus
from app.repositories.ledger_repo import TransactionAuditLogRepository


def void(original: Transaction, *, reason: str, voided_by, now) -> None:
    original.status = TransactionStatus.VOIDED.value
    original.voided_at = now
    original.voided_by = voided_by
    original.void_reason = reason


def stage_replacement_audit(original: Transaction, replacement: Transaction, *, corrected_by, ip_address,
                            extra: Optional[dict] = None) -> None:
    TransactionAuditLogRepository.stage(TransactionAuditLog(
        tenant_id=original.tenant_id,
        transaction_id=original.id,
        action='VOIDED_AND_REPLACED',
        performed_by=corrected_by,
        ip_address=ip_address,
        details={
            'reason': original.void_reason,
            'replacement_transaction_id': replacement.id,
            'previous_category': original.category.value,
            'replacement_category': replacement.category.value,
            'previous_cost_class': original.cost_class.value if original.cost_class else None,
            'replacement_cost_class': replacement.cost_class.value if replacement.cost_class else None,
            'previous_amount': str(original.amount),
            'replacement_amount': str(replacement.amount),
            **(extra or {}),
        },
    ))
    TransactionAuditLogRepository.stage(TransactionAuditLog(
        tenant_id=original.tenant_id,
        transaction_id=replacement.id,
        action='CREATED_AS_CORRECTION',
        performed_by=corrected_by,
        ip_address=ip_address,
        details={'corrected_from_transaction_id': original.id},
    ))


def stage_void_audit(original: Transaction, *, voided_by, ip_address, details: dict) -> None:
    TransactionAuditLogRepository.stage(TransactionAuditLog(
        tenant_id=original.tenant_id,
        transaction_id=original.id,
        action='VOIDED',
        performed_by=voided_by,
        ip_address=ip_address,
        details={'reason': original.void_reason, 'amount': str(original.amount), **details},
    ))
