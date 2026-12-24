from __future__ import annotations

from app import db
from app.models.tenant import Tenant


class TenantRepository:
    @staticmethod
    def get_by_id(tenant_id: int) -> Tenant | None:
        return db.session.get(Tenant, tenant_id)

    @staticmethod
    def farm_ids() -> list[int]:
        """Every farm a daily job tells something: not the demo, not the platform."""
        return [row.id for row in Tenant.query.filter(
            Tenant.is_demo.is_(False), Tenant.is_platform.is_(False)).with_entities(Tenant.id).order_by(Tenant.id)]
