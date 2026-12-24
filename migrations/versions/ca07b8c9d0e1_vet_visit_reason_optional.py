"""A health record's signs of sickness are null when none were given.

Revision ID: ca07b8c9d0e1
Revises: ca06a7b8c9d0
Create Date: 2026-12-18

vet_visits.reason_for_visit loses NOT NULL. No existing record changes. The downgrade must fill the nulls again,
with 'Not recorded'.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca07b8c9d0e1'
down_revision = 'ca06a7b8c9d0'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('vet_visits', 'reason_for_visit', existing_type=sa.Text(), nullable=True)


def downgrade():
    op.execute("UPDATE vet_visits SET reason_for_visit = 'Not recorded' WHERE reason_for_visit IS NULL")
    op.alter_column('vet_visits', 'reason_for_visit', existing_type=sa.Text(), nullable=False)
