from __future__ import annotations

import logging

from flask import g, request
from app.utils.api_errors import ErrorCode, error_response

logger = logging.getLogger(__name__)

PAGE_ACCESS = {
    'dashboard': 'Command Center', 'production': 'Production and milk usage',
    'tasks': 'Daily routine and task view', 'herd': 'Cow register and animal records',
    'breeding': 'Breeding and genetics', 'medical': 'Medical records and veterinary care',
    'feed': 'Feed planning and milk lab',
    'feeding': 'Daily feeding: feeding instructions and recording feed given',
    'customers': 'Customer and buyer management',
    'finance': 'Ledger and financial reports', 'inventory': 'Inventory',
    'reports': 'Farm and milk reports', 'safety': 'Safety dashboard',
    'staff': 'Staff registry', 'payroll': 'Payroll', 'member_admin': 'Member onboarding',
}

ROLE_DEFAULT_PAGE_ACCESS = {
    'FARMER': list(PAGE_ACCESS),
    'ADMIN': list(PAGE_ACCESS),
    # The platform admin has no farm pages (app/services/platform_session_policy.py).
    'SUPER_ADMIN': [],
    'FARM_HAND': ['production', 'tasks', 'herd', 'feeding'],
    'VETERINARY_DOCTOR': ['herd', 'breeding', 'medical'],
    'FARM_SUPERVISOR': ['production', 'tasks', 'herd', 'breeding', 'medical', 'feed', 'reports', 'safety'],
    'FARM_MANAGER': ['dashboard', 'production', 'tasks', 'herd', 'breeding', 'medical', 'feed', 'customers', 'reports', 'safety'],
    'FARM_ADMIN': list(PAGE_ACCESS),
}


# A broader page includes the narrower one: feed planners can also run daily feeding.
PAGE_IMPLIES = {
    'feed': {'feeding'},
}

def page_rules() -> dict:
    """The page keys in display order and which page includes which (BR-041), for the session:
    the frontend shows and checks pages from these instead of its own copies."""
    return {
        'page_keys': list(PAGE_ACCESS),
        'page_implies': {key: sorted(implied) for key, implied in PAGE_IMPLIES.items()},
    }


def role_page_defaults(roles) -> dict:
    """Each role's default pages, as a new login with that role would store them (BR-041)."""
    return {role: normalize_page_access(None, role) for role in sorted(roles)}


# Daily-feeding operations that do not expose costs, prices or recipe formulation.
_DAILY_FEEDING_PATH_PREFIXES = ('/api/v1/nutrition/feeding/',)
_DAILY_FEEDING_BATCH_SUFFIXES = ('/consumption-events', '/consumption-status')


def grants(page_access, page_key) -> bool:
    """Whether a list of granted page keys allows access to page_key."""
    granted = set(page_access or [])
    return page_key in granted or any(page_key in PAGE_IMPLIES.get(key, ()) for key in granted)


def normalize_page_access(value, role=None):
    if value is None:
        return sorted(set(ROLE_DEFAULT_PAGE_ACCESS.get(str(role or '').upper(), [])))
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError('page_access must be a list of page access keys.')
    normalized = sorted(set(value))
    invalid = [item for item in normalized if item not in PAGE_ACCESS]
    if invalid:
        raise ValueError(f'Unknown page access keys: {", ".join(invalid)}.')
    return normalized


def stored_page_access(user) -> list:
    """A user's page access as stored (role defaults when unset). A stored value that cannot be
    read fails closed: no pages, and one warning per request naming only the user id."""
    if user is None:
        return []
    try:
        return normalize_page_access(getattr(user, 'page_access', None), getattr(user, 'role', None))
    except ValueError:
        _warn_unreadable(getattr(user, 'id', None))
        return []


def _warn_unreadable(user_id) -> None:
    from flask import has_app_context

    warned = getattr(g, 'unreadable_page_access', None) if has_app_context() else None
    if warned is not None and user_id in warned:
        return
    if has_app_context():
        g.unreadable_page_access = (warned or set()) | {user_id}
    logger.warning('Stored page_access of user %s is unreadable; treated as no pages.', user_id)


# Unit helpers (kg per bucket, ...) serve daily feeding; both paths are the same feature.
_UNIT_HELPER_PATHS = ('/api/units/conversions', '/api/v1/nutrition/units/conversions')


def page_key_for_path(path: str):
    path = path or ''
    if path.startswith(_UNIT_HELPER_PATHS):
        return 'feeding'
    if path.startswith(_DAILY_FEEDING_PATH_PREFIXES):
        return 'feeding'
    if path.startswith('/api/v1/nutrition/batches/') and path.endswith(_DAILY_FEEDING_BATCH_SUFFIXES):
        return 'feeding'
    if path.startswith(('/api/breeding/', '/api/breeding')):
        return 'breeding'
    if path.startswith('/api/herd/genetic-progress'):
        return 'breeding'
    if path.startswith(('/api/v1/tasks/', '/api/routine/')):
        return 'tasks'
    if path.startswith(('/api/v1/herd/feeding-plan', '/api/v1/feed/', '/api/lab/', '/api/clerk/')):
        return 'feed'
    if path.startswith(('/api/v1/animals/', '/api/animals/')) and 'yield-target' in path:
        return 'feed'
    if path.startswith(('/api/v1/animals/', '/api/animals/')):
        return 'herd'
    if path.startswith(('/api/ledger', '/api/deliveries', '/api/transactions', '/api/receipts', '/api/buyers')):
        return 'finance'
    if path.startswith('/api/production/milk-drop-alerts'):
        return 'medical'
    if path.startswith('/api/export/'):
        return 'herd'
    if path.startswith('/api/hr/payroll'):
        return 'payroll'
    if path.startswith('/api/hr/'):
        return 'staff'
    if path.startswith('/api/onboarding/'):
        return 'member_admin'
    if path.startswith(('/api/tenant/cooperatives/', '/api/tenant/members/')):
        return 'member_admin'
    if path.startswith('/api/finance/'):
        return 'customers' if any(part in path for part in ('/customers', '/buyers')) else 'finance'
    if path.startswith(('/api/buyers/', '/api/customers/')):
        return 'customers'
    if path.startswith('/api/inventory'):
        return 'inventory'
    if path.startswith('/api/reports'):
        return 'reports'
    if path.startswith(('/api/safety', '/api/api/safety')):
        return 'safety'
    if path.startswith(('/api/clinical/', '/api/veterinary/', '/api/medical/')):
        return 'medical'
    if path.startswith(('/api/v1/breeding/', '/api/v1/genetics/')):
        return 'breeding'
    if path.startswith(('/api/nutrition/', '/api/feed/', '/api/v1/feed/', '/api/v1/nutrition/')):
        return 'feed'
    if path.startswith('/api/herdsman/'):
        return 'tasks'
    if path.startswith('/api/herd/'):
        return 'herd'
    if path.startswith('/api/operations/'):
        if any(part in path for part in ('breeding', 'semen', 'heat-observations', 'genetic-progress')):
            return 'breeding'
        if any(part in path for part in ('medical', 'vet', 'clinical', 'milk-drop-alerts')):
            return 'medical'
        if any(part in path for part in ('herd', 'animals', 'cows', 'calving')):
            return 'herd'
        if any(part in path for part in ('lab', 'clerk')):
            return 'feed'
        return 'production'
    if path.startswith(('/api/production/', '/api/milk-dispositions/')):
        return 'production'
    if path.startswith('/api/v1/dashboard/'):
        return 'dashboard'
    if path in {'/api/dashboard', '/api/command-center'} or path.startswith(('/api/dashboard/', '/api/command-center/')):
        return 'dashboard'
    if path.startswith('/api/') and any(part in path for part in ('/milk-logs', '/production-log', '/milk-production')):
        return 'production'
    return None


def _route_has_own_gate() -> bool:
    """A route whose action replaces its path's page (access_policy ``path_page_gate=False``)."""
    from flask import current_app
    from app.services.access_policy import waives_path_page_gate

    return waives_path_page_gate(current_app.view_functions.get(request.endpoint))


def enforce_page_access():
    if request.method == 'OPTIONS' or not request.path.startswith('/api/'):
        return None
    actor_id = getattr(g, 'actor_id', None)
    page_key = page_key_for_path(request.path)
    if actor_id is None or page_key is None or _route_has_own_gate():
        return None
    from app import db
    from app.models.user import User
    user = db.session.get(User, int(actor_id))
    if user is not None and user.role == 'SUPER_ADMIN':
        return None  # Farm pages do not apply; app/services/platform_session_policy.py decides.
    page_access = stored_page_access(user)
    if user and not grants(page_access, page_key):
        return error_response(ErrorCode.FORBIDDEN, 'This page is not included in your farm access.', status=403)
    return None
