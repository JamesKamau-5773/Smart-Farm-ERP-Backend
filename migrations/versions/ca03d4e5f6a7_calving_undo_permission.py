"""Undoing a calving has its own permission, given by the farm owner.

Revision ID: ca03d4e5f6a7
Revises: ca02c3d4e5f6
Create Date: 2026-12-17

Adds users.can_undo_calvings, false for everyone: the owner has the permission without it, and gives it to
others one by one. Who changed it and when goes to the existing audit_logs.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca03d4e5f6a7'
down_revision = 'ca02c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('can_undo_calvings', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('users', 'can_undo_calvings')
