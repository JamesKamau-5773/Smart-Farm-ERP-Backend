"""Which health records the Medical Records figures count: the one place these rules live."""
from sqlalchemy import and_, or_

from app.models.livestock import VetVisit
from app.services.follow_up_rules import OPEN_STATUSES, waiting_records

UNDER_TREATMENT = 'Not Required'  # the app's name for it
RESOLVED_STATUS = 'Completed'
CRITICAL_SEVERITY = 'High'


def figures() -> dict:
    """Each figure with its condition on VetVisit. The follow-ups are those of the pending list, whatever their date.

    A record without a status is open only while a follow-up waits: nobody said whether it is still treated.
    """
    waiting = waiting_records()
    is_open = or_(VetVisit.follow_up_status.in_((UNDER_TREATMENT, *OPEN_STATUSES)), waiting)
    return {
        'open_count': is_open,
        'critical_count': and_(is_open, VetVisit.severity == CRITICAL_SEVERITY),
        'follow_ups_waiting_count': waiting,
        'resolved_count': VetVisit.follow_up_status == RESOLVED_STATUS,
    }
