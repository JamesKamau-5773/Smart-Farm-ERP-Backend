"""A health record's severity is null when nobody chose one (BR-057).

Revision ID: ca05f6a7b8c9
Revises: ca04e5f6a7b8
Create Date: 2026-12-18

vet_visits.severity loses NOT NULL and its default 'Medium'. No existing record changes: which of the saved
"Medium" values somebody chose is not known. The downgrade must fill the nulls again, with 'Medium'.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca05f6a7b8c9'
down_revision = 'ca04e5f6a7b8'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('vet_visits', 'severity', existing_type=sa.String(10), nullable=True, server_default=None)


def downgrade():
    op.execute("UPDATE vet_visits SET severity = 'Medium' WHERE severity IS NULL")
    op.alter_column('vet_visits', 'severity', existing_type=sa.String(10), nullable=False, server_default='Medium')
