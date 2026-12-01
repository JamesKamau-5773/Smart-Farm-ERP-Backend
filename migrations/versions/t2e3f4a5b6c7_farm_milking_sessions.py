"""The farm's milking sessions (BR-034).

Revision ID: t2e3f4a5b6c7
Revises: s1d2e3f4a5b6
Create Date: 2026-11-26

* New nullable column farms.milking_sessions (JSON list such as ["Morning", "Evening"]). NULL
  means the default, Morning and Evening; it is set through PATCH /api/farm/settings.

No existing row is changed. Downgrade drops the column (and any sessions farms have saved).
"""
from alembic import op
import sqlalchemy as sa


revision = 't2e3f4a5b6c7'
down_revision = 's1d2e3f4a5b6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('farms', sa.Column('milking_sessions', sa.JSON(), nullable=True))


def downgrade():
    op.drop_column('farms', 'milking_sessions')
