from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


ALLOWED_TENANT_TYPES = {"single", "cooperative"}


def normalize_tenant_type(value: Optional[str]) -> str:
    if not value:
        return "single"
    value = value.strip().lower()
    if value not in ALLOWED_TENANT_TYPES:
        raise ValueError(f"Invalid tenant_type '{value}'. Must be one of: {sorted(ALLOWED_TENANT_TYPES)}")
    return value


def public_tenant_id(tenant_pk: int) -> str:
    return f"tenant_{tenant_pk}"


def public_farm_id(farm_pk: int) -> str:
    return f"farm_{farm_pk}"


def public_cooperative_id(tenant_pk: int, tenant_type: Optional[str]) -> Optional[str]:
    """The tenant's public id when it is a cooperative; None for a single farm."""
    return public_tenant_id(tenant_pk) if normalize_tenant_type(tenant_type) == 'cooperative' else None


def cooperative_name(tenant_name: Optional[str], tenant_type: Optional[str]) -> Optional[str]:
    return tenant_name if normalize_tenant_type(tenant_type) == 'cooperative' else None


def parse_public_id(value: str, prefix: str) -> str:
    value = str(value or "").strip()
    if value.startswith(prefix):
        return value[len(prefix) :]
    return value


def parse_public_int_id(value: str, prefix: str) -> int:
    raw = parse_public_id(value, prefix)
    return int(raw)


def build_auth_payload(*,
    user_id: int,
    name: str,
    username: str,
    phone_number: str,
    role: str,
    requires_password_reset: bool,
    farm_location: Optional[str],
    tenant_pk: int,
    tenant_name: str,
    tenant_type: str,
    active_farm_pk: Optional[int],
    active_farm_name: Optional[str],
    available_farms: List[Tuple[int, str]],
    page_access: Optional[List[str]] = None,
) -> Dict[str, Any]:
    tenant_type = normalize_tenant_type(tenant_type)

    farms_payload = [{"id": public_farm_id(fid), "name": fname} for fid, fname in available_farms]
    return {
        "sub": str(user_id),
        "name": name,
        "username": username,
        "phone_number": phone_number,
        "role": role,
        "requires_password_reset": requires_password_reset,
        "tenant_id": public_tenant_id(tenant_pk),
        # Set only for a cooperative tenant; a single farm has none (tell them apart by tenant_type).
        "cooperative_id": public_cooperative_id(tenant_pk, tenant_type),
        "tenant_name": tenant_name,
        "cooperative_name": cooperative_name(tenant_name, tenant_type),
        "tenant_type": tenant_type,
        "farm_location": farm_location,
        # None only for platform sessions, whose tenant has no farm.
        "farm_id": public_farm_id(active_farm_pk) if active_farm_pk is not None else None,
        "farm_name": active_farm_name,
        "available_farms": farms_payload,
        "page_access": page_access,
    }
