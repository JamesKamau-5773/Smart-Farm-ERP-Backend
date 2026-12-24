"""What it means when the database refuses to save an animal.

Each rule has its own answer. Anything else is a fault of ours and stays one: it is never reported as
a tag that is already taken.
"""
from __future__ import annotations

from sqlalchemy.exc import IntegrityError

from app.utils.api_errors import ApiError, ErrorCode

TAG_TAKEN = 'uq_cows_tenant_active_tag_number'
UNKNOWN_DAM = 'cows_dam_id_fkey'


def tag_taken() -> ApiError:
    return ApiError(ErrorCode.CONFLICT, 'An active cow with this tag_number already exists for this tenant.', 409)


def cow_save_error(error: IntegrityError) -> Exception:
    """The error to raise for a refused save: the answer for a known rule, otherwise ``error`` itself."""
    rule = getattr(getattr(error.orig, 'diag', None), 'constraint_name', None)
    if rule == TAG_TAKEN:
        return tag_taken()
    if rule == UNKNOWN_DAM:
        return ApiError(ErrorCode.VALIDATION_ERROR, 'dam_id is not an animal on record.', 400,
                        fields={'dam_id': 'not_found'})
    return error
