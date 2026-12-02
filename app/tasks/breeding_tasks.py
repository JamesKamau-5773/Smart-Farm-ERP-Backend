from __future__ import annotations

import logging

from app import celery as celery_app
from app.models.notification import NotificationKind

log = logging.getLogger(__name__)


@celery_app.task(bind=True, max_retries=3, default_retry_delay=60)
def send_breeding_reminder(self, tenant_id: int, breeding_log_id: int, kind: str) -> dict:
    """The day-21 return-to-heat or day-45 pregnancy check reminder of one insemination
    (app/services/breeding_reminder_service.py). Safe to retry: the notification is written once."""
    from app.services.breeding_reminder_service import BreedingReminderService

    try:
        return BreedingReminderService.send(tenant_id, breeding_log_id, kind)
    except Exception as exc:
        log.exception('Failed to send the %s reminder for breeding_log_id=%s', kind, breeding_log_id)
        raise self.retry(exc=exc)


@celery_app.task(bind=True, max_retries=3, default_retry_delay=60)
def send_pregnancy_check_reminder(self, tenant_id: int, cow_id: int, breeding_log_id: int) -> dict:
    """Deprecated name, kept so reminders queued before the rename still run: it was always the
    day-21 reminder, which is a return-to-heat check, not a pregnancy check."""
    from app.services.breeding_reminder_service import BreedingReminderService

    try:
        return BreedingReminderService.send(tenant_id, breeding_log_id, NotificationKind.RETURN_TO_HEAT_CHECK)
    except Exception as exc:
        log.exception('Failed to send the return-to-heat reminder for breeding_log_id=%s', breeding_log_id)
        raise self.retry(exc=exc)


@celery_app.task(name='app.tasks.breeding_tasks.send_heat_window_notifications')
def send_heat_window_notifications() -> dict:
    """Daily at 06:00 farm time (celery beat, app/celery_utils.py): every farm's heat windows that
    open today or tomorrow. Safe to run again: each notification is written once."""
    from app.services.heat_alert_service import HeatAlertService

    return HeatAlertService.notify_all_farms()
