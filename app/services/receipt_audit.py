"""The receipt audit trail (receipt_audit_logs, append-only): who did what to which receipt.
Details carry ids, languages and fingerprints only, never names, phones or amounts."""
from __future__ import annotations

from app import db
from app.models.finance import Receipt, ReceiptAuditLog


def record(receipt: Receipt, action: str, performed_by: int | None, ip_address: str | None = None,
           details: dict | None = None) -> None:
    db.session.add(ReceiptAuditLog(
        tenant_id=receipt.tenant_id,
        receipt_id=receipt.id,
        action=action,
        performed_by=performed_by,
        ip_address=ip_address,
        details=details,
    ))
