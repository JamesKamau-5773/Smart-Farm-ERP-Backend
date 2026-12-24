"""Ledger entries that adjust a buyer's balance say why.

Revision ID: ca09d0e1f2a3
Revises: ca08c9d0e1f2
Create Date: 2026-12-20

Two nullable columns on transactions, and a check that only an entry on a buyer's account has a reason. No existing
entry changes. The downgrade loses the reasons and notes; the entries and the balances stay.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca09d0e1f2a3'
down_revision = 'ca08c9d0e1f2'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('transactions', sa.Column('adjustment_reason', sa.String(length=30), nullable=True))
    op.add_column('transactions', sa.Column('adjustment_note', sa.String(length=255), nullable=True))
    op.create_check_constraint(
        'ck_transactions_adjustment', 'transactions',
        "adjustment_reason IS NULL OR (adjustment_reason IN ('opening_balance', 'payment_entered_wrongly', 'other') "
        "AND transaction_type IN ('DEBIT', 'CREDIT') AND customer_id IS NOT NULL)")


def downgrade():
    op.drop_constraint('ck_transactions_adjustment', 'transactions', type_='check')
    op.drop_column('transactions', 'adjustment_note')
    op.drop_column('transactions', 'adjustment_reason')
