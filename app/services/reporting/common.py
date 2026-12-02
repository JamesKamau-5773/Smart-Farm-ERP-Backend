"""What the report builders share: the request's dates, the farm header and money rounding."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Optional

from dateutil.relativedelta import relativedelta

from app.models.farm import Farm
from app.models.tenant import Tenant
from app.services.reporting.document import FarmInfo
from app.services.request_scope import FarmScope
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.datetimes import parse_iso_date
from app.utils.numbers import to_decimal

CENTS = Decimal('0.01')
FOOTER = 'Generated from records entered in Maziwa Smart.'


def money(value) -> Decimal:
    return to_decimal(value).quantize(CENTS)


def parse_date_arg(args, name: str) -> Optional[date]:
    """A ``YYYY-MM-DD`` query argument, None when absent; an unreadable value is a 400 (never a silent default)."""
    raw = args.get(name)
    try:
        return parse_iso_date(raw, allow_time=True)
    except (TypeError, ValueError):
        raise ApiError(ErrorCode.VALIDATION_ERROR, f'{name} must be a date like 2026-01-31.',
                       fields={name: 'invalid'}) from None


def require_ordered(start: date, end: date) -> None:
    if end < start:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'end_date cannot be earlier than start_date.',
                       fields={'end_date': 'before_start_date'})


def months_after(value: date, months: int) -> date:
    return value + relativedelta(months=months)


def farm_info(scope: FarmScope) -> FarmInfo:
    """The farm the session works in, else the workspace's first active farm, else the workspace."""
    farm = None
    if scope.farm_id is not None:
        farm = Farm.query.filter_by(id=scope.farm_id, tenant_id=scope.tenant_id).first()
    if farm is None:
        farm = Farm.query.filter_by(tenant_id=scope.tenant_id, is_active=True).order_by(Farm.id).first()
    if farm is not None:
        return FarmInfo(name=farm.name)  # farms store no location yet
    tenant = Tenant.query.filter_by(id=scope.tenant_id).first()
    return FarmInfo(name=tenant.name if tenant else 'Farm')


def slug(value: str, fallback: str) -> str:
    """A safe piece of a file name: lower case letters, digits and underscores."""
    cleaned = re.sub(r'[^a-z0-9]+', '_', (value or '').lower()).strip('_')[:40].strip('_')
    return cleaned or fallback
