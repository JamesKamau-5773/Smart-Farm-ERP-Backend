"""A cow's breed is optional.

Revision ID: ca02c3d4e5f6
Revises: ca01b2c3d4e5
Create Date: 2026-12-17

cows.breed_status may be null: nobody said. Existing rows are not changed.

Downgrade has to give the cows without a breed a value again: "Foundation", what the older code saved
for them.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca02c3d4e5f6'
down_revision = 'ca01b2c3d4e5'
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column('cows', 'breed_status', existing_type=sa.String(50), nullable=True)


def downgrade():
    op.execute("UPDATE cows SET breed_status = 'Foundation' WHERE breed_status IS NULL")
    op.alter_column('cows', 'breed_status', existing_type=sa.String(50), nullable=False)
