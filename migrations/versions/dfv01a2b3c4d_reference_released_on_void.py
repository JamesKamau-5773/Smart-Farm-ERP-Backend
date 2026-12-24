"""A voided ledger entry releases its reference code.

Revision ID: dfv01a2b3c4d
Revises: ca09d0e1f2a3
Create Date: 2026-12-23

A reference (an M-Pesa code) stays unique per account among entries that are not voided, so a corrected payment's
replacement can keep the payment's code. The table-wide unique constraint becomes a partial unique index. No row
changes. The downgrade fails while two entries of an account share a reference (one of them voided); nothing is lost.
"""
from alembic import op
import sqlalchemy as sa


revision = 'dfv01a2b3c4d'
down_revision = 'ca09d0e1f2a3'
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint('uq_transactions_tenant_reference_code', 'transactions', type_='unique')
    op.create_index(
        'uq_transactions_tenant_reference_code_live', 'transactions', ['tenant_id', 'reference_code'], unique=True,
        postgresql_where=sa.text("status <> 'VOIDED' AND reference_code IS NOT NULL"))


def downgrade():
    op.drop_index('uq_transactions_tenant_reference_code_live', table_name='transactions')
    op.create_unique_constraint('uq_transactions_tenant_reference_code', 'transactions', ['tenant_id', 'reference_code'])
