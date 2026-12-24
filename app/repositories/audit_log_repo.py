from __future__ import annotations

from sqlalchemy import func

from app import db
from app.models.audit import AuditLog


class AuditLogRepository:
    @staticmethod
    def latest(entity_type: str, entity_ids, actions) -> dict[int, AuditLog]:
        """The newest entry with one of ``actions`` for each of ``entity_ids``, by entity id. The caller has scoped the ids
        to the tenant (audit_logs holds no tenant)."""
        ids = list(entity_ids)
        if not ids:
            return {}
        newest = db.session.query(func.max(AuditLog.id)).filter(
            AuditLog.entity_type == entity_type, AuditLog.entity_id.in_(ids), AuditLog.action.in_(list(actions)),
        ).group_by(AuditLog.entity_id)
        return {log.entity_id: log for log in AuditLog.query.filter(AuditLog.id.in_(newest)).all()}
