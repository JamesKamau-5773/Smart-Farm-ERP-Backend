"""Drying: the farm's setting, a cow's planned date, the "still milking" answers and the daily reminder.

Also the vet's name on a health record (vet_visits.vet_name), null when nobody gave it.

Revision ID: ca04e5f6a7b8
Revises: ca03d4e5f6a7
Create Date: 2026-12-18

* farms.days_to_dry_before_calving: 60 for every existing farm, 30 to 90.
* cows.planned_dry_date, and calving_records.planned_dry_date so undoing a calving brings it back.
* still_milking_answers: who said a cow is still milked, and when.
* notifications: the kind DRYING_REMINDER, and details (the cows a reminder lists).

No cow's status or dry date changes. The downgrade deletes the drying reminders: the older check
constraint does not allow them.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca04e5f6a7b8'
down_revision = 'ca03d4e5f6a7'
branch_labels = None
depends_on = None

_KINDS = ('RETURN_TO_HEAT_CHECK', 'PREGNANCY_CHECK_DUE', 'HEAT_WINDOW_OPENS_TOMORROW', 'HEAT_WINDOW_OPENS_TODAY')


def _allow_kinds(*kinds):
    op.drop_constraint('ck_notifications_kind_valid', 'notifications', type_='check')
    op.create_check_constraint('ck_notifications_kind_valid', 'notifications',
                               'kind IN ({})'.format(', '.join(f"'{kind}'" for kind in kinds)))


def upgrade():
    op.add_column('farms', sa.Column('days_to_dry_before_calving', sa.Integer(), nullable=False, server_default='60'))
    op.create_check_constraint('ck_farms_days_to_dry_valid', 'farms', 'days_to_dry_before_calving BETWEEN 30 AND 90')
    op.add_column('cows', sa.Column('planned_dry_date', sa.Date(), nullable=True))
    op.add_column('calving_records', sa.Column('planned_dry_date', sa.Date(), nullable=True))
    op.add_column('vet_visits', sa.Column('vet_name', sa.String(120), nullable=True))
    op.create_table(
        'still_milking_answers',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('cow_id', sa.Integer(), sa.ForeignKey('cows.id', ondelete='CASCADE'), nullable=False),
        sa.Column('answered_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('answered_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_still_milking_answers_cow_id', 'still_milking_answers', ['cow_id'])
    op.create_index('ix_still_milking_answers_tenant_answered', 'still_milking_answers', ['tenant_id', 'answered_at'])
    op.add_column('notifications', sa.Column('details', sa.JSON(), nullable=True))
    _allow_kinds(*_KINDS, 'DRYING_REMINDER')


def downgrade():
    op.execute("DELETE FROM notifications WHERE kind = 'DRYING_REMINDER'")
    _allow_kinds(*_KINDS)
    op.drop_column('notifications', 'details')
    op.drop_table('still_milking_answers')
    op.drop_column('vet_visits', 'vet_name')
    op.drop_column('calving_records', 'planned_dry_date')
    op.drop_column('cows', 'planned_dry_date')
    op.drop_constraint('ck_farms_days_to_dry_valid', 'farms', type_='check')
    op.drop_column('farms', 'days_to_dry_before_calving')
