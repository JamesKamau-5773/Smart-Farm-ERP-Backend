"""What the signed-in user may do to buyers of the Buyers page, for the buyer answers (BR-067).

Each flag is ``access_policy.allows`` on the action that guards the route, the same evaluation as ``GET /api/auth/me``
``capabilities``, so the screen and the server cannot disagree. Record-level rules still apply (for example only a posted
payment from a buyer can be corrected).
"""
from __future__ import annotations

from app.services.access_policy import CUSTOMERS_ARCHIVE, CUSTOMERS_BALANCE_ADJUST, LEDGER_CORRECT, allows
from app.utils.current_user import live_user

FLAGS = (
    ('can_adjust_balance', CUSTOMERS_BALANCE_ADJUST),   # POST /customers/<id>/adjustments (and its preview)
    ('can_correct_payments', LEDGER_CORRECT),           # POST /transactions/<id>/corrections and /cancel
    ('can_archive', CUSTOMERS_ARCHIVE),                 # POST /customers/<id>/archive and /restore
)


def for_user(user) -> dict:
    return {flag: bool(user is not None and allows(user, action)) for flag, action in FLAGS}


def for_current_user() -> dict:
    return for_user(live_user())
