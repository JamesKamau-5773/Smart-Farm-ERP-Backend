"""Farm notifications (breeding reminders and heat alerts) with read state per user.

Revision ID: v4a5b6c7d8e9
Revises: u3f4a5b6c7d8
Create Date: 2026-12-02

* New table notifications: one row per farm, kind, subject and date (the unique key is the dedupe
  the reminder and heat alert tasks rely on), with the message in English and Kiswahili.
* New table notification_reads: which user has read which notification (one row per pair), so
  one user reading a notification never marks it read for anyone else.

No existing row is written or changed. Reminders queued before this revision run under the old
task name and write their notification once these tables exist. Downgrade drops both tables (and
every notification and read mark written).
"""
from alembic import op
import sqlalchemy as sa


revision = 'v4a5b6c7d8e9'
down_revision = 'u3f4a5b6c7d8'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'notifications',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(40), nullable=False),
        sa.Column('subject_id', sa.Integer(), nullable=False),
        sa.Column('cow_id', sa.Integer(), sa.ForeignKey('cows.id', ondelete='CASCADE'), nullable=True),
        sa.Column('due_date', sa.Date(), nullable=False),
        sa.Column('message_en', sa.Text(), nullable=False),
        sa.Column('message_sw', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('tenant_id', 'kind', 'subject_id', 'due_date',
                            name='uq_notifications_tenant_kind_subject_date'),
        sa.CheckConstraint(
            "kind IN ('RETURN_TO_HEAT_CHECK', 'PREGNANCY_CHECK_DUE', 'HEAT_WINDOW_OPENS_TOMORROW', "
            "'HEAT_WINDOW_OPENS_TODAY')", name='ck_notifications_kind_valid',
        ),
    )
    op.create_index('ix_notifications_tenant_id', 'notifications', ['tenant_id'])
    op.create_index('ix_notifications_cow_id', 'notifications', ['cow_id'])
    op.create_index('ix_notifications_tenant_created', 'notifications', ['tenant_id', 'created_at'])

    op.create_table(
        'notification_reads',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('notification_id', sa.Integer(), sa.ForeignKey('notifications.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('notification_id', 'user_id', name='uq_notification_reads_notification_user'),
    )
    op.create_index('ix_notification_reads_user_id', 'notification_reads', ['user_id'])


def downgrade():
    op.drop_index('ix_notification_reads_user_id', table_name='notification_reads')
    op.drop_table('notification_reads')
    op.drop_index('ix_notifications_tenant_created', table_name='notifications')
    op.drop_index('ix_notifications_cow_id', table_name='notifications')
    op.drop_index('ix_notifications_tenant_id', table_name='notifications')
    op.drop_table('notifications')
