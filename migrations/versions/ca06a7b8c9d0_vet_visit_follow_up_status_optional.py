"""A health record's follow-up status is null when none was sent.

Revision ID: ca06a7b8c9d0
Revises: ca05f6a7b8c9
Create Date: 2026-12-18

vet_visits.follow_up_status loses NOT NULL. No existing record changes: which of the saved "Not Required" values
somebody chose is not known. The downgrade must fill the nulls again, with 'Not Required'.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca06a7b8c9d0'
down_revision = 'ca05f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('vet_visits', 'follow_up_status', existing_type=sa.String(20), nullable=True)


def downgrade():
    op.execute("UPDATE vet_visits SET follow_up_status = 'Not Required' WHERE follow_up_status IS NULL")
    op.alter_column('vet_visits', 'follow_up_status', existing_type=sa.String(20), nullable=False)
