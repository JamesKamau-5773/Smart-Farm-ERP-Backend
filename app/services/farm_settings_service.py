"""The farm's own settings (BR-034): today which milking sessions it milks."""
from __future__ import annotations

from app import db
from app.models.farm import Farm
from app.models.supply import MilkSession
from app.services.request_scope import FarmScope
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.jwt_payload import public_farm_id


class FarmSettingsService:
    @staticmethod
    def active_farm(scope: FarmScope) -> Farm:
        farm = Farm.query.filter_by(id=scope.farm_id, tenant_id=scope.tenant_id).first() if scope.farm_id else None
        if farm is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Farm not found.', 404)
        return farm

    @staticmethod
    def describe(farm: Farm) -> dict:
        return {'farm_id': public_farm_id(farm.id), 'milking_sessions': farm.sessions}

    @staticmethod
    def update(farm: Farm, data: dict) -> dict:
        if 'milking_sessions' in data:
            farm.milking_sessions = FarmSettingsService._sessions(data['milking_sessions'])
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
