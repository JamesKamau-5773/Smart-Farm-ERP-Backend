"""One ledger PAYMENT per payment reference (Phase 4).

Revision ID: x6c7d8e9f0a1
Revises: w5b6c7d8e9f0
Create Date: 2026-12-03

* New partial unique index uq_subscription_ledger_payment_reference on
  subscription_ledger_entries (reference) WHERE kind = 'PAYMENT': a receipt credits one farm
  once, even when two writers race (the code also checks first, for a readable refusal).

Add-only: no row is changed. Downgrade drops the index.
"""
from alembic import op
import sqlalchemy as sa


revision = 'x6c7d8e9f0a1'
down_revision = 'w5b6c7d8e9f0'
branch_labels = None
depends_on = None


def upgrade():
    op.create_index('uq_subscription_ledger_payment_reference', 'subscription_ledger_entries', ['reference'],
                    unique=True, postgresql_where=sa.text("kind = 'PAYMENT'"))


def downgrade():
    op.drop_index('uq_subscription_ledger_payment_reference', table_name='subscription_ledger_entries')
