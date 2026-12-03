"""Farm notifications: written at most once per farm, kind, subject and date; read state per user;
emailed to each recipient through the existing email task.

Recipients are the farm's active users the ``notifications.view`` action allows (owner and farm
admins, and staff with the breeding page): the same rule decides who may list them.
"""
from __future__ import annotations

import html
import logging
from dataclasses import asdict
from datetime import date
from typing import Optional

from sqlalchemy import and_, func, literal, select
from sqlalchemy.dialects.postgresql import insert

from app import db
from app.models.notification import Notification, NotificationKind, NotificationRead
from app.models.user import User
from app.services.access_policy import NOTIFICATIONS_VIEW, role_allows
from app.services.email_sender import EmailMessage
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import utc_now
from app.utils.language import DEFAULT_LANGUAGE, LANGUAGES

log = logging.getLogger(__name__)


# kind -> (English title, Kiswahili title), for email subjects
TITLES = {
    NotificationKind.RETURN_TO_HEAT_CHECK: ('Watch for return to heat', 'Angalia kurudi kwenye joto'),
    NotificationKind.PREGNANCY_CHECK_DUE: ('Pregnancy check due', 'Wakati wa kupima mimba'),
    NotificationKind.HEAT_WINDOW_OPENS_TOMORROW: ('Heat expected tomorrow', 'Joto linatarajiwa kesho'),
    NotificationKind.HEAT_WINDOW_OPENS_TODAY: ('Heat window opens today', 'Kipindi cha joto kinaanza leo'),
}


def user_language(user) -> str:
    """The language a user reads notifications in. No language is stored for users yet, so this is
    English for everyone until a ``language`` setting exists; this is the one place that reads it."""
    language = getattr(user, 'language', None)
    return language if language in LANGUAGES else DEFAULT_LANGUAGE


class NotificationService:
    # -- writing -------------------------------------------------------------------------------

    @classmethod
    def create_once(cls, *, tenant_id: int, kind: str, subject_id: int, due_date: date, message_en: str,
                    message_sw: str, cow_id: Optional[int] = None) -> Optional[int]:
        """The new notification's id, or None when the farm already has this kind for this subject
        and date. The unique key decides inside one INSERT, so two concurrent tasks cannot both write.
        A new notification is then emailed; that can never undo or block the notification."""
        statement = insert(Notification).values(
            tenant_id=tenant_id, kind=kind, subject_id=subject_id, cow_id=cow_id, due_date=due_date,
            message_en=message_en, message_sw=message_sw, created_at=utc_now(),
        ).on_conflict_do_nothing(constraint='uq_notifications_tenant_kind_subject_date').returning(Notification.id)
        new_id = db.session.execute(statement).scalar()
        db.session.commit()
        if new_id is not None:
            cls.queue_emails(new_id)
        return new_id

    @staticmethod
    def recipients(tenant_id: int) -> list:
        users = User.query.filter(User.tenant_id == tenant_id, User.is_active.is_(True)).order_by(User.id).all()
        return [user for user in users if role_allows(user, NOTIFICATIONS_VIEW)]

    @classmethod
    def queue_emails(cls, notification_id: int) -> int:
        """Queue one email per recipient with an address, in that recipient's language, on the
        existing email task. Best effort: failures are logged, never raised. Returns how many were queued."""
        queued = 0
        try:
            from app.tasks.notification_tasks import send_email_task

            notification = db.session.get(Notification, notification_id)
            for user in cls.recipients(notification.tenant_id):
                if not user.email:
                    continue
                try:
                    send_email_task.delay(asdict(cls.email_for(notification, user)))
                    queued += 1
                except Exception:
                    log.exception('Could not queue notification %s email for user %s.', notification_id, user.id)
        except Exception:
            log.exception('Could not queue the emails of notification %s.', notification_id)
        return queued

    @staticmethod
    def email_for(notification: Notification, user) -> EmailMessage:
        language = user_language(user)
        english, kiswahili = TITLES.get(notification.kind, ('Farm notification', 'Taarifa ya shamba'))
        title = kiswahili if language == 'sw' else english
        body = notification.message(language)
        return EmailMessage(
            to=user.email,
            subject=f'Maziwa Smart: {title}',
            text=body,
            html=f'<p>{html.escape(body)}</p>',
        )

    # -- reading -------------------------------------------------------------------------------

    @staticmethod
    def _read_join(user_id: int):
        return and_(NotificationRead.notification_id == Notification.id, NotificationRead.user_id == user_id)

    @classmethod
    def unread_count(cls, tenant_id: int, user_id: int) -> int:
        return db.session.query(func.count(Notification.id)).outerjoin(NotificationRead, cls._read_join(user_id)).filter(
            Notification.tenant_id == tenant_id, NotificationRead.id.is_(None),
        ).scalar() or 0

    @classmethod
    def list_for(cls, tenant_id: int, user, page: int, per_page: int) -> dict:
        """Unread first, then newest first; each message in the user's language."""
        language = user_language(user)
        query = db.session.query(Notification, NotificationRead.read_at).outerjoin(
            NotificationRead, cls._read_join(user.id),
        ).filter(Notification.tenant_id == tenant_id).order_by(
            NotificationRead.id.isnot(None), Notification.created_at.desc(), Notification.id.desc(),
        )
        total = query.order_by(None).count()
        rows = query.limit(per_page).offset((page - 1) * per_page).all()
        return {
            'items': [cls.serialize(notification, read_at, language) for notification, read_at in rows],
            'unread_count': cls.unread_count(tenant_id, user.id),
            'language': language,
            'meta': {'page': page, 'per_page': per_page, 'total': total, 'pages': -(-total // per_page)},
        }

    @staticmethod
    def serialize(notification: Notification, read_at, language: str) -> dict:
        return {
            'id': notification.id,
            'kind': notification.kind,
            'message': notification.message(language),
            'cow_id': notification.cow_id,
            'breeding_log_id': notification.breeding_log_id,
            'related_date': notification.due_date.isoformat(),
            'created_at': notification.created_at.isoformat(),
            'read': read_at is not None,
            'read_at': read_at.isoformat() if read_at else None,
        }

    # -- read state (per user) -----------------------------------------------------------------

    @classmethod
    def mark_read(cls, tenant_id: int, user, notification_id: int) -> dict:
        notification = Notification.query.filter_by(id=notification_id, tenant_id=tenant_id).first()
        if notification is None:
            raise ApiError(ErrorCode.NOT_FOUND, 'Notification not found.')
        db.session.execute(insert(NotificationRead).values(
            notification_id=notification.id, user_id=user.id, read_at=utc_now(),
        ).on_conflict_do_nothing(constraint='uq_notification_reads_notification_user'))
        db.session.commit()
        read_at = db.session.query(NotificationRead.read_at).filter_by(
            notification_id=notification.id, user_id=user.id).scalar()
        return {**cls.serialize(notification, read_at, user_language(user)),
                'unread_count': cls.unread_count(tenant_id, user.id)}

    @classmethod
    def mark_all_read(cls, tenant_id: int, user) -> dict:
        unread = select(Notification.id, literal(user.id), literal(utc_now())).outerjoin(
            NotificationRead, cls._read_join(user.id),
        ).where(Notification.tenant_id == tenant_id, NotificationRead.id.is_(None))
        marked = db.session.execute(insert(NotificationRead).from_select(
            ['notification_id', 'user_id', 'read_at'], unread,
        ).on_conflict_do_nothing(constraint='uq_notification_reads_notification_user').returning(NotificationRead.id)).all()
        db.session.commit()
        return {'marked_read': len(marked), 'unread_count': cls.unread_count(tenant_id, user.id)}
