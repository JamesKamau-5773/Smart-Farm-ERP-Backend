"""Notifications for a farm: one row per thing to tell the farm, written once.

A notification is about one subject on one date: for the breeding reminders an insemination and
its check date, for heat alerts a cow and the day her predicted heat window opens, for the drying
reminder the whole farm and the day it is sent. The unique key
(tenant, kind, subject, date) is the dedupe, so a retried or rescheduled task never writes a second
one, while a cow's next heat cycle is a new notification. The text is stored in English and
Kiswahili, so either can be shown. Whether it has been read is kept per user (NotificationRead).
"""
from app import db
from app.utils.clock import utc_now


class NotificationKind:
    RETURN_TO_HEAT_CHECK = 'RETURN_TO_HEAT_CHECK'      # subject: a breeding log, 21 days after AI
    PREGNANCY_CHECK_DUE = 'PREGNANCY_CHECK_DUE'        # subject: a breeding log, 45 days after AI
    HEAT_WINDOW_OPENS_TOMORROW = 'HEAT_WINDOW_OPENS_TOMORROW'  # subject: a cow; date: window start
    HEAT_WINDOW_OPENS_TODAY = 'HEAT_WINDOW_OPENS_TODAY'        # subject: a cow; date: window start
    DRYING_REMINDER = 'DRYING_REMINDER'                # subject: the farm (tenant); date: the day it was sent

    ALL = (RETURN_TO_HEAT_CHECK, PREGNANCY_CHECK_DUE, HEAT_WINDOW_OPENS_TOMORROW, HEAT_WINDOW_OPENS_TODAY,
           DRYING_REMINDER)
    ABOUT_A_BREEDING_LOG = (RETURN_TO_HEAT_CHECK, PREGNANCY_CHECK_DUE)


class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    kind = db.Column(db.String(40), nullable=False)
    subject_id = db.Column(db.Integer, nullable=False)  # what it is about; the kind says what that is
    cow_id = db.Column(db.Integer, db.ForeignKey('cows.id', ondelete='CASCADE'), nullable=True, index=True)
    due_date = db.Column(db.Date, nullable=False)       # the day it is about (check date, window start)
    message_en = db.Column(db.Text, nullable=False)
    message_sw = db.Column(db.Text, nullable=False)
    # Structured facts behind the message, so the frontend can word it itself; null for kinds without any.
    # DRYING_REMINDER: {'cows': [...]}, the cows as they stood that day.
    details = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        db.UniqueConstraint('tenant_id', 'kind', 'subject_id', 'due_date', name='uq_notifications_tenant_kind_subject_date'),
        db.CheckConstraint(
            "kind IN ('RETURN_TO_HEAT_CHECK', 'PREGNANCY_CHECK_DUE', 'HEAT_WINDOW_OPENS_TOMORROW', "
            "'HEAT_WINDOW_OPENS_TODAY', 'DRYING_REMINDER')", name='ck_notifications_kind_valid',
        ),
        db.Index('ix_notifications_tenant_created', 'tenant_id', 'created_at'),
    )

    @property
    def breeding_log_id(self):
        return self.subject_id if self.kind in NotificationKind.ABOUT_A_BREEDING_LOG else None

    def message(self, language: str) -> str:
        return self.message_sw if language == 'sw' else self.message_en


class NotificationRead(db.Model):
    """One user has read one notification (read state is per user, never shared)."""
    __tablename__ = 'notification_reads'

    id = db.Column(db.Integer, primary_key=True)
    notification_id = db.Column(db.Integer, db.ForeignKey('notifications.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    read_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        db.UniqueConstraint('notification_id', 'user_id', name='uq_notification_reads_notification_user'),
    )
