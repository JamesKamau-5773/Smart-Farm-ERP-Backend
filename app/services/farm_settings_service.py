"""The farm's own settings: which milking sessions it milks (BR-034), the phone it prints on receipts, and how
many days before calving it dries its cows."""
from __future__ import annotations

from app import db
from app.models.farm import Farm
from app.models.supply import MilkSession
from app.services.drying_rules import DEFAULT_DAYS_TO_DRY, MAX_DAYS_TO_DRY, MIN_DAYS_TO_DRY, SHORT_DRY_PERIOD_DAYS
from app.services.request_scope import FarmScope
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.jwt_payload import public_farm_id
from app.utils.phone import InvalidPhoneNumber, to_e164

SHORT_DRY_PERIOD = {
    'code': 'SHORT_DRY_PERIOD', 'field': 'days_to_dry_before_calving',
    'message': f'A dry period shorter than {SHORT_DRY_PERIOD_DAYS} days can reduce her next milk.',
}


class FarmSettingsService:
    @staticmethod
    def active_farm(scope: FarmScope) -> Farm:
        farm = Farm.query.filter_by(id=scope.farm_id, tenant_id=scope.tenant_id).first() if scope.farm_id else None
        if farm is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Farm not found.', 404)
        return farm

    @staticmethod
    def describe(farm: Farm) -> dict:
        return {'farm_id': public_farm_id(farm.id), 'milking_sessions': farm.sessions,
                'receipt_phone': farm.receipt_phone,
                'days_to_dry_before_calving': farm.days_to_dry_before_calving,
                'warnings': FarmSettingsService._warnings(farm)}

    @staticmethod
    def _warnings(farm: Farm) -> list:
        """About the settings as they stand, so a read and a save say the same."""
        return [SHORT_DRY_PERIOD] if farm.days_to_dry_before_calving < SHORT_DRY_PERIOD_DAYS else []

    @staticmethod
    def days_to_dry(tenant_id: int) -> int:
        """Cows belong to the tenant, not to one farm, so a tenant with several farms uses its first one's."""
        days = db.session.query(Farm.days_to_dry_before_calving).filter_by(tenant_id=tenant_id).order_by(Farm.id).limit(1).scalar()
        return DEFAULT_DAYS_TO_DRY if days is None else days

    @staticmethod
    def update(farm: Farm, data: dict) -> dict:
        if 'milking_sessions' in data:
            farm.milking_sessions = FarmSettingsService._sessions(data['milking_sessions'])
        if 'receipt_phone' in data:
            farm.receipt_phone = FarmSettingsService._receipt_phone(data['receipt_phone'])
        if 'days_to_dry_before_calving' in data:
            farm.days_to_dry_before_calving = FarmSettingsService._days_to_dry(data['days_to_dry_before_calving'])
        db.session.commit()
        return FarmSettingsService.describe(farm)

    @staticmethod
    def _days_to_dry(raw) -> int:
        if type(raw) is not int or not MIN_DAYS_TO_DRY <= raw <= MAX_DAYS_TO_DRY:  # True is an int to isinstance.
            raise ApiError(ErrorCode.VALIDATION_ERROR,
                           f'days_to_dry_before_calving must be a whole number from {MIN_DAYS_TO_DRY} to {MAX_DAYS_TO_DRY}.',
                           fields={'days_to_dry_before_calving': 'invalid'})
        return raw

    @staticmethod
    def _sessions(raw) -> list:
        if isinstance(raw, list) and not raw:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'milking_sessions needs at least one session.',
                           fields={'milking_sessions': 'required'})
        sessions = [MilkSession.normalize(value) if isinstance(value, str) else None for value in raw] \
            if isinstance(raw, list) else [None]
        if None in sessions or len(set(sessions)) != len(sessions):
            raise ApiError(ErrorCode.VALIDATION_ERROR,
                           f"milking_sessions must list sessions from {', '.join(MilkSession.ALL)}, each once.",
                           fields={'milking_sessions': 'invalid'})
        return MilkSession.ordered(sessions)

    @staticmethod
    def _receipt_phone(raw) -> str | None:
        """Empty clears it (receipts then show no phone); anything else must be a valid number."""
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None
        try:
            return to_e164(raw if isinstance(raw, str) else '')
        except InvalidPhoneNumber:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'receipt_phone must be a valid phone number.',
                           fields={'receipt_phone': 'invalid'}) from None
