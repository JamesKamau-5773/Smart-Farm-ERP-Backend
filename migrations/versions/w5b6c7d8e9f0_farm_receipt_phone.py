"""Farms: an optional phone number the owner chooses to print on customer receipts.

Revision ID: w5b6c7d8e9f0
Revises: v4a5b6c7d8e9
Create Date: 2026-12-03

* New nullable column farms.receipt_phone (E.164). Empty by default: a receipt never shows a
  user's own phone unless the owner sets this field in the farm settings.

No existing row is written or changed. Downgrade drops the column (and every phone set in it).
"""
from alembic import op
import sqlalchemy as sa


revision = 'w5b6c7d8e9f0'
down_revision = 'v4a5b6c7d8e9'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('farms', sa.Column('receipt_phone', sa.String(length=20), nullable=True))


def downgrade():
    op.drop_column('farms', 'receipt_phone')
