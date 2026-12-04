"""The two reminders after an insemination, scheduled from one place for every create route.

Day 21 (RETURN_TO_HEAT_CHECK_DAYS): watch the cow for a return to heat (she is not pregnant if
she comes on heat). Day 45 (PREGNANCY_CHECK_DAYS): the pregnancy check is due. When a reminder
runs it writes a notification only if that check is due now by ReproductionService.insemination_timing:
so never for a log whose outcome is recorded, or one whose AI date was moved since. The notification
service keeps it to one per farm, kind and insemination.
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from app import db
from app.models.livestock import BreedingLog, Cow
from app.models.notification import NotificationKind
from app.services.notification_service import NotificationService
from app.services.reproduction_service import ReproductionService
from app.utils.clock import farm_timezone

log = logging.getLogger(__name__)

SEND_AT = time(6, 0)  # farm-local time the reminder goes out on its day

# kind -> (days after AI, the timing flag that must be true, English, Kiswahili)
REMINDERS = {
    NotificationKind.RETURN_TO_HEAT_CHECK: (
        ReproductionService.RETURN_TO_HEAT_CHECK_DAYS, 'return_to_heat_check_due',
        'Watch {cow} for return to heat: {days} days since AI on {date}. If she comes on heat, she is '
        'not pregnant; plan a repeat service.',
        'Mwangalie {cow} kama atarudi kwenye joto: siku {days} tangu kupandishwa (AI) tarehe {date}. '
        'Akirudi kwenye joto hana mimba; panga kupandisha tena.',
    ),
    NotificationKind.PREGNANCY_CHECK_DUE: (
        ReproductionService.PREGNANCY_CHECK_DAYS, 'pregnancy_check_due',
        'Pregnancy check due for {cow}: {days} days since AI on {date}. Ask the vet to confirm the pregnancy.',
        'Ni wakati wa kupima mimba ya {cow}: siku {days} tangu kupandishwa (AI) tarehe {date}. '
        'Mwombe daktari wa mifugo athibitishe mimba.',
    ),
}


class BreedingReminderService:
    @staticmethod
    def schedule(breeding_log: BreedingLog) -> None:
        """Queue both reminders for this insemination. Best effort: a broker outage must never fail
        the insemination already committed, so dispatch errors are logged and swallowed."""
        from app.tasks.breeding_tasks import send_breeding_reminder

        for kind, (days, *_rest) in REMINDERS.items():
            due = breeding_log.insemination_date + timedelta(days=days)
            eta = datetime.combine(due, SEND_AT, tzinfo=farm_timezone())
            try:
                send_breeding_reminder.apply_async(args=[breeding_log.tenant_id, breeding_log.id, kind], eta=eta)
            except Exception:
                log.exception('Failed to schedule the %s reminder for breeding_log_id=%s (tenant_id=%s)',
                              kind, breeding_log.id, breeding_log.tenant_id)

    @staticmethod
    def send(tenant_id: int, breeding_log_id: int, kind: str) -> dict:
        """Write the reminder's notification if it is due now; say why not otherwise."""
        if kind not in REMINDERS:
            return {'status': 'skipped', 'reason': 'unknown_kind'}
        breeding_log = db.session.get(BreedingLog, breeding_log_id)
        if breeding_log is None or breeding_log.tenant_id != tenant_id:
            return {'status': 'skipped', 'reason': 'breeding_log_not_found'}
        if breeding_log.status != ReproductionService.OUTCOME_PENDING:
            return {'status': 'skipped', 'reason': 'outcome_recorded'}

        days, flag, english, kiswahili = REMINDERS[kind]
        timing = ReproductionService.insemination_timing(breeding_log.insemination_date, breeding_log.status)
        if not timing[flag]:
            return {'status': 'skipped', 'reason': 'not_due'}

        cow = db.session.get(Cow, breeding_log.cow_id)
        words = {
            'cow': (cow.name or cow.tag_number) if cow else f'cow #{breeding_log.cow_id}',
            'days': days,
            'date': breeding_log.insemination_date.strftime('%d %b %Y'),
        }
        notification_id = NotificationService.create_once(
            tenant_id=tenant_id, kind=kind, subject_id=breeding_log.id, cow_id=breeding_log.cow_id,
            due_date=breeding_log.insemination_date + timedelta(days=days),
            message_en=english.format(**words), message_sw=kiswahili.format(**words),
        )
        if notification_id is None:
            return {'status': 'skipped', 'reason': 'duplicate'}
        return {'status': 'created', 'notification_id': notification_id}
