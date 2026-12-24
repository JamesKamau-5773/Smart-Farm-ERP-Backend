"""When a health record still waits for a follow-up: the one place this rule lives.

It waits until its status is Completed or Cancelled:
* with a follow-up date, whatever the status, none included;
* without a date, when the status says so (Pending, Scheduled, Overdue), or when no status was given and a
  follow-up was asked for.
"""
from datetime import date
from typing import Optional

from sqlalchemy import and_, or_

from app.models.livestock import VetVisit

OPEN_STATUSES = ('Pending', 'Scheduled', 'Overdue')
CLOSED_STATUSES = ('Completed', 'Cancelled')
VALID_STATUSES = frozenset({'Not Required', *OPEN_STATUSES, *CLOSED_STATUSES})


def is_waiting(status: Optional[str], day: Optional[date], asked_for: bool) -> bool:
    if status in CLOSED_STATUSES:
        return False
    return day is not None or status in OPEN_STATUSES or (status is None and asked_for)


def waiting_records():
    """``is_waiting`` as a condition on VetVisit. It reads the status and date themselves, so records saved
    before this rule are found without being changed."""
    status = VetVisit.follow_up_status
    return and_(
        or_(status.is_(None), status.notin_(CLOSED_STATUSES)),
        or_(VetVisit.follow_up_date.isnot(None), status.in_(OPEN_STATUSES),
            and_(status.is_(None), VetVisit.follow_up_required.is_(True))),
    )
