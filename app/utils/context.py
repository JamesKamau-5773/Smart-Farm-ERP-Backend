"""The tenant a request acts for: the single source for every route, service and repository.

The tenant comes from the signed token's ``tenant_id`` claim and nothing else, in the exact form
the app issues (``tenant_<positive int>``), and must still be the signed-in user's tenant in the
database (security-relevant state is read live, never trusted from the token alone).

* ``require_tenant_id()`` for routes: the tenant, or ``401 UNAUTHENTICATED`` with
  ``details.reason`` ``tenant_missing``, ``tenant_invalid`` or ``tenant_changed``.
* ``current_tenant_id()``: the tenant or ``None``, for code that has its own fallback.
* ``tenant_scope(tenant_id)`` for repositories: the explicit tenant, else the request's; never an
  unscoped query.
* ``check_tenant_header()`` (a before-request hook): an ``X-Tenant-ID`` header that disagrees
  with the token is ``403 FORBIDDEN`` with ``details.reason`` ``tenant_mismatch``
  (``tenant_mismatch_response()``, also used where a request body names another tenant).
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

from flask import g, has_request_context, request

from app.utils.api_errors import ApiError, ErrorCode, error_response

TENANT_MISSING = 'tenant_missing'
TENANT_INVALID = 'tenant_invalid'
TENANT_CHANGED = 'tenant_changed'
TENANT_MISMATCH = 'tenant_mismatch'
TENANT_ERROR_MESSAGE = 'Missing or invalid tenant in token.'
TENANT_HEADER = 'X-Tenant-ID'

_PUBLIC_TENANT_ID = re.compile(r'^tenant_([1-9][0-9]*)$')
# The header may carry the public id or the bare number (as the dashboard always accepted).
_HEADER_TENANT_ID = re.compile(r'^(?:tenant_)?([1-9][0-9]*)$')


class TenantScopeRequired(RuntimeError):
    """A tenant-data query was attempted without a tenant: a programming error, never unscoped."""


def parse_tenant_claim(value) -> Optional[int]:
    """The tenant primary key from a token claim, or None unless it is exactly ``tenant_<n>``."""
    match = _PUBLIC_TENANT_ID.match(value) if isinstance(value, str) else None
    return int(match.group(1)) if match else None


def _verified_claims() -> dict:
    from flask_jwt_extended import get_jwt

    try:
        return get_jwt() or {}
    except RuntimeError:  # no verified token in this request
        return {}


def _resolve() -> Tuple[Optional[int], Optional[str]]:
    if not has_request_context():
        return None, TENANT_MISSING
    claims = _verified_claims()
    cache_key = (claims.get('jti'), claims.get('sub'))
    cached = getattr(g, '_tenant_resolution', None)
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    result = _resolve_claims(claims)
    g._tenant_resolution = (cache_key, result)
    return result


def _resolve_claims(claims: dict) -> Tuple[Optional[int], Optional[str]]:
    raw = claims.get('tenant_id')
    if raw in (None, ''):
        return None, TENANT_MISSING
    tenant_id = parse_tenant_claim(raw)
    if tenant_id is None:
        return None, TENANT_INVALID

    from app import db
    from app.models.user import User

    try:
        user = db.session.get(User, int(claims.get('sub')))
    except (TypeError, ValueError):
        user = None
    if user is None or user.tenant_id != tenant_id:
        return None, TENANT_CHANGED
    return tenant_id, None


def current_tenant_id() -> Optional[int]:
    return _resolve()[0]


def require_tenant_id() -> int:
    tenant_id, reason = _resolve()
    if tenant_id is None:
        raise ApiError(ErrorCode.UNAUTHENTICATED, TENANT_ERROR_MESSAGE, 401, details={'reason': reason})
    return tenant_id


def tenant_scope(tenant_id: Optional[int] = None) -> int:
    if tenant_id is not None:
        return tenant_id
    resolved = current_tenant_id()
    if resolved is None:
        raise TenantScopeRequired('Tenant data must be queried with a tenant.')
    return resolved


def check_tenant_header():
    """Before every request: a stated tenant must be the token's tenant."""
    raw = request.headers.get(TENANT_HEADER)
    if not raw or request.method == 'OPTIONS' or getattr(g, 'actor_id', None) is None:
        return None
    match = _HEADER_TENANT_ID.match(raw.strip())
    if match is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid X-Tenant-ID header.', status=400)
    tenant_id = current_tenant_id()
    if tenant_id is not None and int(match.group(1)) != tenant_id:
        return tenant_mismatch_response()
    return None


def tenant_mismatch_response():
    """The request names a tenant other than the session's: 403, told apart by its reason."""
    return error_response(ErrorCode.FORBIDDEN, 'Tenant context mismatch.', status=403,
                          details={'reason': TENANT_MISMATCH})
