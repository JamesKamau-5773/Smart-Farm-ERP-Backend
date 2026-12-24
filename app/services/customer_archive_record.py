"""Who archived or restored a buyer (a customer), and when: kept in the audit trail (audit_logs), never on the buyer.

One entry per change of status, by the signed-in user of the request. ``archive_change`` on a buyer is the newest one,
or null when the buyer was never archived (or was archived before this was recorded).
"""
from __future__ import annotations

from typing import Optional

from app.models.audit import AuditLog
from app.models.finance import Customer
from app.repositories.audit_log_repo import AuditLogRepository
from app.services.audit_service import record_request_audit
from app.utils.user_display import name_for_user

ENTITY_TYPE = 'Customer'
ARCHIVED = 'CUSTOMER_ARCHIVED'
RESTORED = 'CUSTOMER_RESTORED'
_ACTIONS = {ARCHIVED: 'archived', RESTORED: 'restored'}


def stage(customer: Customer, *, archived: bool, before: str) -> None:
    """Stages the entry in the caller's unit of work, which commits it with the change."""
    record_request_audit(ARCHIVED if archived else RESTORED, ENTITY_TYPE, customer.id,
                         old_value={'status': before}, new_value={'status': customer.status}, commit=False)


def latest_changes(customers) -> dict[int, Optional[dict]]:
    """``archive_change`` for each customer, by id."""
    ids = [customer.id for customer in customers]
    logs = AuditLogRepository.latest(ENTITY_TYPE, ids, _ACTIONS)
    return {customer_id: _serialize(logs.get(customer_id)) for customer_id in ids}


def _serialize(log: Optional[AuditLog]) -> Optional[dict]:
    if log is None:
        return None
    return {
        'action': _ACTIONS[log.action],
        'at': log.timestamp.isoformat() if log.timestamp else None,
        'by_user_id': log.user_id,
        'by_name': name_for_user(log.user),
    }
