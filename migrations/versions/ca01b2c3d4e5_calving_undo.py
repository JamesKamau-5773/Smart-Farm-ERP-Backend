"""Calvings that can be undone, and whether an added cow has calved.

Revision ID: ca01b2c3d4e5
Revises: rc04d5e6f7a8
Create Date: 2026-12-17

* cows.has_calved: what the farmer stated on Add Cow. Null (every existing cow) means not stated.
* lactation_cycles.is_undone: the cycle of an undone calving, kept but never counted.
* New table calving_records: per calving, the mother's state just before it and, once undone, who
  undid it, when and why. Calvings recorded before this have no row: their earlier state is unknown,
  and nothing is backfilled.

Add-only. Downgrade drops them (and with them which calvings were undone).
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca01b2c3d4e5'
down_revision = 'rc04d5e6f7a8'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('cows', sa.Column('has_calved', sa.Boolean(), nullable=True))
    op.add_column('lactation_cycles',
                  sa.Column('is_undone', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        'calving_records',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('event_id', sa.Integer(), sa.ForeignKey('animal_events.id', ondelete='CASCADE'), nullable=False),
        sa.Column('lactation_cycle_id', sa.Integer(),
                  sa.ForeignKey('lactation_cycles.id', ondelete='SET NULL'), nullable=True),
        sa.Column('state_saved', sa.Boolean(), nullable=False),
        sa.Column('register_status', sa.String(50), nullable=True),
        sa.Column('milking_status', sa.String(50), nullable=True),
        sa.Column('dry_date', sa.Date(), nullable=True),
        sa.Column('last_calving_date', sa.Date(), nullable=True),
        sa.Column('active_cycle_id', sa.Integer(),
                  sa.ForeignKey('lactation_cycles.id', ondelete='SET NULL'), nullable=True),
        sa.Column('pregnancy_status', sa.String(50), nullable=True),
        sa.Column('due_date', sa.Date(), nullable=True),
        sa.Column('insemination_outcome', sa.String(20), nullable=True),
        sa.Column('calf_ids', sa.JSON(), nullable=True),
        sa.Column('undone_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('undone_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('undo_reason', sa.String(200), nullable=True),
        sa.UniqueConstraint('event_id', name='uq_calving_records_event_id'),
    )
    op.create_index('ix_calving_records_tenant_id', 'calving_records', ['tenant_id'])


def downgrade():
    op.drop_index('ix_calving_records_tenant_id', table_name='calving_records')
    op.drop_table('calving_records')
    op.drop_column('lactation_cycles', 'is_undone')
    op.drop_column('cows', 'has_calved')
