"""Scheduled job runs, and an index for cleaning up idempotency records.

Revision ID: s1d2e3f4a5b6
Revises: r0c1d2e3f4a5
Create Date: 2026-11-23

* New table job_runs: one row per run of a scheduled job (flask jobs run <name>).
* New index on idempotency_records.created_at, so the cleanup job deletes old records in
  batches without scanning the whole table.

No existing row is changed.
"""
from alembic import op
import sqlalchemy as sa


revision = 's1d2e3f4a5b6'
down_revision = 'r0c1d2e3f4a5'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'job_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('summary', sa.JSON(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('running', 'succeeded', 'failed', 'skipped')", name='ck_job_runs_status'),
    )
    op.create_index('ix_job_runs_name_started_at', 'job_runs', ['name', 'started_at'])
    op.create_index('ix_idempotency_records_created_at', 'idempotency_records', ['created_at'])


def downgrade():
    op.drop_index('ix_idempotency_records_created_at', table_name='idempotency_records')
    # The table holds only run history created after this revision.
    op.drop_index('ix_job_runs_name_started_at', table_name='job_runs')
    op.drop_table('job_runs')
