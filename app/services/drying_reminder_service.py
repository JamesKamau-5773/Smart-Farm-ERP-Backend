"""The daily drying reminder: one notification per farm per day, listing the cows whose turn it is.

A cow is listed UPCOMING_DAYS before her day to dry, on the day, and every OVERDUE_REMINDER_DAYS while
overdue. What was listed is kept in the notifications themselves, so a missed run is caught up once
and nothing is listed twice. It only tells: no milking status is ever changed here.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Optional

from app import db
from app.models.livestock import Cow
from app.models.notification import Notification, NotificationKind
from app.repositories.tenant_repo import TenantRepository
from app.services.drying_board_service import DryingBoardService
from app.services.drying_rules import OVERDUE_REMINDER_DAYS, UPCOMING_DAYS
from app.services.drying_schedule_service import DUE, OVERDUE, UPCOMING, Drying
from app.services.notification_service import NotificationService
from app.utils.clock import farm_today

log = logging.getLogger(__name__)

# (state, English, Kiswahili), in the order they are told.
GROUPS = ((OVERDUE, 'Overdue', 'Wamechelewa'), (DUE, 'Due today', 'Leo'), (UPCOMING, 'Coming up', 'Wanaokaribia'))
MESSAGE_EN = 'Cows to dry. {cows}. They stay on the milking list until you confirm they are dried.'
MESSAGE_SW = ("Ng'ombe wa kukaushwa. {cows}. Watabaki kwenye orodha ya kukamuliwa hadi uthibitishe kuwa "
              'wamekaushwa.')


def milestone(drying: Drying) -> Optional[date]:
    """The latest reminder day she has reached, or None when the first is still ahead."""
    if drying.state == UPCOMING:
        return drying.due_date - timedelta(days=UPCOMING_DAYS)
    if drying.state in (DUE, OVERDUE):
        days_late = -drying.days_left
        return drying.due_date + timedelta(days=days_late - days_late % OVERDUE_REMINDER_DAYS)
    return None


class DryingReminderService:
    @classmethod
    def notify(cls, tenant_id: int, today: date) -> bool:
        """Whether a notification was written."""
        reached = [cls._entry(cow, drying, milestone(drying))
                   for cow, drying in DryingBoardService.scheduled(tenant_id, today) if milestone(drying)]
        if not reached:
            return False
        told = cls._already_told(tenant_id, min(entry['milestone'] for entry in reached))
        cows = sorted((entry for entry in reached if cls._key(entry) not in told),
                      key=lambda entry: (entry['due_date'], entry['tag_number']))
        if not cows:
            return False
        return NotificationService.create_once(
            tenant_id=tenant_id, kind=NotificationKind.DRYING_REMINDER, subject_id=tenant_id, due_date=today,
            message_en=MESSAGE_EN.format(cows=cls._listed(cows, 1)),
            message_sw=MESSAGE_SW.format(cows=cls._listed(cows, 2)), details={'cows': cows}) is not None

    @classmethod
    def notify_all_farms(cls, today: Optional[date] = None) -> dict:
        """The daily run. One farm's failure is logged and does not stop the others."""
        today = today or farm_today()
        tenant_ids = TenantRepository.farm_ids()
        summary = {'farms': len(tenant_ids), 'created': 0, 'failed': 0}
        for tenant_id in tenant_ids:
            try:
                summary['created'] += cls.notify(tenant_id, today)
            except Exception:
                db.session.rollback()
                log.exception('The drying reminder of tenant %s failed.', tenant_id)
                summary['failed'] += 1
        return summary

    @staticmethod
    def _entry(cow: Cow, drying: Drying, reached: date) -> dict:
        return {'cow_id': cow.id, 'name': cow.name, 'tag_number': cow.tag_number, **drying.as_dict(),
                'milestone': reached.isoformat()}

    @staticmethod
    def _key(entry: dict) -> tuple:
        return entry['cow_id'], entry['due_date'], entry['milestone']

    @classmethod
    def _already_told(cls, tenant_id: int, since: str) -> set:
        """``since``: no reminder about a milestone is older than the milestone."""
        rows = db.session.query(Notification.details).filter(
            Notification.tenant_id == tenant_id, Notification.kind == NotificationKind.DRYING_REMINDER,
            Notification.due_date >= date.fromisoformat(since))
        return {cls._key(entry) for (details,) in rows for entry in details['cows']}

    @staticmethod
    def _listed(cows: list[dict], language: int) -> str:
        groups = []
        for group in GROUPS:
            names = [f"{entry['name'] or entry['tag_number']} ({entry['tag_number']}, "
                     f"{date.fromisoformat(entry['due_date']).strftime('%d %b')})"
                     for entry in cows if entry['state'] == group[0]]
            if names:
                groups.append(f"{group[language]}: {', '.join(names)}")
        return '. '.join(groups)
