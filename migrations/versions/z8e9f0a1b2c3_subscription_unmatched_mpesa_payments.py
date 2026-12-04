"""Unmatched M-Pesa subscription payments (Phase 4).

Revision ID: z8e9f0a1b2c3
Revises: y7d8e9f0a1b2
Create Date: 2026-12-03

* New table subscription_unmatched_mpesa_payments: a success callback that matches no payment
  request (receipt unique, amount, masked phone, transaction time; never the full number or the
  body). Listed for settlement by hand; never credits time.

Add-only. Downgrade drops the table.
"""
from alembic import op
import sqlalchemy as sa


revision = 'z8e9f0a1b2c3'
down_revision = 'y7d8e9f0a1b2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'subscription_unmatched_mpesa_payments',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('mpesa_receipt', sa.String(32), nullable=False),
        sa.Column('checkout_request_id', sa.String(64), nullable=True),
        sa.Column('amount_kes', sa.Numeric(12, 2), nullable=True),
        sa.Column('phone_masked', sa.String(20), nullable=True),
        sa.Column('transaction_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('mpesa_receipt', name='subscription_unmatched_mpesa_payments_mpesa_receipt_key'),
    )


def downgrade():
    op.drop_table('subscription_unmatched_mpesa_payments')
