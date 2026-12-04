"""The farm's own settings: which milking sessions it milks (BR-034) and the phone it prints on receipts."""
from __future__ import annotations

from app import db
from app.models.farm import Farm
from app.models.supply import MilkSession
from app.services.request_scope import FarmScope
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.jwt_payload import public_farm_id
from app.utils.phone import InvalidPhoneNumber, to_e164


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
                'receipt_phone': farm.receipt_phone}

    @staticmethod
    def update(farm: Farm, data: dict) -> dict:
        if 'milking_sessions' in data:
            farm.milking_sessions = FarmSettingsService._sessions(data['milking_sessions'])
        if 'receipt_phone' in data:
            farm.receipt_phone = FarmSettingsService._receipt_phone(data['receipt_phone'])
        db.session.commit()
        return FarmSettingsService.describe(farm)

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
