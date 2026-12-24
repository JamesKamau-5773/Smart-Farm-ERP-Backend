"""Giving and removing the permission to undo a calving. Who has it and who may change it is decided in
access_policy; this saves the change and records who made it."""
from __future__ import annotations

from app.models.user import User
from app.services.access_policy import STAFF_CALVING_UNDO_GRANT, allows, has_calving_undo, is_farm_owner
from app.services.audit_service import record_request_audit
from app.utils.api_errors import ApiError, ErrorCode

FIELD = 'can_undo_calvings'
AUDIT_ACTION = 'STAFF_CALVING_UNDO_ACCESS'


class CalvingUndoAccess:
    @staticmethod
    def describe(target: User | None, viewer: User | None) -> dict:
        """For the staff list: does this person have it, and may ``viewer`` change that."""
        return {
            FIELD: target is not None and has_calving_undo(target),
            'can_change_undo_access': (target is not None and viewer is not None and not is_farm_owner(target)
                                       and allows(viewer, STAFF_CALVING_UNDO_GRANT)),
        }

    @staticmethod
    def check(target: User, value, actor: User) -> bool:
        """The value to save, or ApiError. Changes nothing."""
        if not allows(actor, STAFF_CALVING_UNDO_GRANT):
            raise ApiError(ErrorCode.FORBIDDEN, 'Only the farm owner can change who may undo a calving.', 403)
        if not isinstance(value, bool):
            raise ApiError(ErrorCode.VALIDATION_ERROR, f'{FIELD} must be true or false.', 400, fields={FIELD: 'invalid'})
        if is_farm_owner(target):
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'The farm owner can always undo a calving.', 400,
                           fields={FIELD: 'owner_always_has_it'})
        return value

    @staticmethod
    def save(target: User, value: bool) -> None:
        """A checked value. The caller commits it together with its audit entry."""
        if target.can_undo_calvings == value:
            return
        record_request_audit(AUDIT_ACTION, 'User', target.id, old_value={FIELD: target.can_undo_calvings},
                             new_value={FIELD: value}, commit=False)
        target.can_undo_calvings = value
