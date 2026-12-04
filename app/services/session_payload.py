"""The session fields (BR-038): one body for GET /api/auth/me and every answer that starts a
session (login, demo, two-factor verify, switch farm, register, Google sign-up, invitation
claim, password reset), so the frontend never needs a follow-up /me read.

Everything is read live from the database and the clock. The token's claims are built apart
(``build_auth_payload`` in AuthService) and are not this body.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from app.services.access_policy import (
    MEMBERS_INVITE, STAFF_ONBOARD, allows, capabilities_for, member_roles_assignable_by, staff_roles_assignable_by,
)
from app.services import subscription_service
from app.services.account_state_service import AccountStateService
from app.services.farm_context import farm_context
from app.services.page_access import page_rules, role_page_defaults, stored_page_access
from app.utils.clock import to_farm_date
from app.utils.jwt_payload import (
    cooperative_name, normalize_tenant_type, public_cooperative_id, public_farm_id, public_tenant_id,
)
from app.utils.user_display import ROLE_LABELS, name_for_employee, name_for_user


def session_farms(tenant) -> list:
    """The farms a session of this tenant may switch between (none for the platform tenant)."""
    from app.services.platform_tenant import PlatformTenant

    if tenant is None or PlatformTenant.is_platform(tenant):
        return []
    return list(getattr(tenant, 'farms', []) or [])


def session_fields(user, *, tenant, active_farm, farms, auth_method: str, jti: Optional[str],
                   expires_at: Optional[datetime]) -> dict:
    from app.services.auth_service import AuthService

    tenant_type = normalize_tenant_type(tenant.tenant_type) if tenant else None
    assignable_roles = member_roles_assignable_by(user) if allows(user, MEMBERS_INVITE, jti) else []
    staff_roles = staff_roles_assignable_by(user) if allows(user, STAFF_ONBOARD, jti) else []
    return {
        'id': user.id,
        'name': name_for_user(user),
        'username': user.username,
        'phone_number': AuthService._resolve_phone_number(user),
        'email': user.email,
        'role': user.role,
        # For the profile page: how to show the role, since when, and the staff record if linked.
        'role_label': ROLE_LABELS.get(user.role, 'Team member'),
        'member_since': to_farm_date(user.created_at).isoformat() if user.created_at else None,
        'staff_profile': _staff_profile(user),
        'is_active': user.is_active,
        'requires_password_reset': bool(user.requires_password_reset),
        'farm_location': getattr(user, 'farm_location', None),
        'tenant_id': public_tenant_id(tenant.id) if tenant else None,
        'tenant_name': tenant.name if tenant else None,
        'tenant_type': tenant_type,
        # Set only for a cooperative tenant; a single farm has none (tell them apart by tenant_type).
        'cooperative_id': public_cooperative_id(tenant.id, tenant.tenant_type) if tenant else None,
        'cooperative_name': cooperative_name(tenant.name, tenant.tenant_type) if tenant else None,
        # None only for platform sessions, whose tenant has no farm.
        'farm_id': public_farm_id(active_farm.id) if active_farm else None,
        'farm_name': active_farm.name if active_farm else None,
        'available_farms': [{'id': public_farm_id(farm.id), 'name': farm.name} for farm in farms],
        'permissions': [user.role],
        'page_access': stored_page_access(user),
        # The protected actions this user may take (app/services/access_policy.py); the same rules
        # decide at the routes. docs/contracts/capabilities.md lists them.
        'capabilities': capabilities_for(user, jti),
        # The roles this user may give an invited member; [] when they may not invite (BR-037).
        'assignable_roles': assignable_roles,
        # The roles this user may give a staff member's login (staff onboarding, staff invites);
        # [] without staff.onboard (BR-044). The same helper decides at those routes.
        'assignable_staff_roles': staff_roles,
        # BR-041: the page keys and which page includes which (every session), and the default
        # pages of each role this user may give a member or a staff login ({} when none), so the
        # page access form starts from the backend's defaults.
        **page_rules(),
        'role_page_defaults': role_page_defaults(set(assignable_roles) | set(staff_roles)),
        'session_expires_at': expires_at.isoformat().replace('+00:00', 'Z') if expires_at else None,
        # The farm's subscription (app/services/subscription_service.py): null until subscriptions
        # start (SUBSCRIPTION_LAUNCH_DATE), {"status": "EXEMPT", ...null} for the demo and the platform.
        'subscription': subscription_service.describe(tenant),
        **farm_context(active_farm),
        **AccountStateService.describe(user, auth_method, jti=jti),
    }


def _staff_profile(user):
    """The employee record linked to this login, or None. Only what the person may see of themselves."""
    employee = getattr(user, 'employee_profile', None)
    if not employee:
        return None
    return {
        'employee_id': employee.id,
        'full_name': name_for_employee(employee),
        'job_title': employee.role,
        'hire_date': employee.hire_date.isoformat() if employee.hire_date else None,
        'status': employee.status,
    }
