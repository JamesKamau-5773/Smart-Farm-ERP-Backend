"""Subscription payment requests: M-Pesa STK pushes (Phase 4).

Revision ID: y7d8e9f0a1b2
Revises: x6c7d8e9f0a1
Create Date: 2026-12-03

* New table subscription_payment_requests: one STK push for a farm's subscription, with what
  it charges frozen at start (amount, tier, active animals, price table date), the phone only
  masked and as a keyed hash, Daraja's checkout id (unique), the receipt (unique), the ledger
  entry it became (unique) and its status.
* Partial unique index: at most one PENDING request per farm.

Add-only. Downgrade drops the table.
"""
from alembic import op
import sqlalchemy as sa


revision = 'y7d8e9f0a1b2'
down_revision = 'x6c7d8e9f0a1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'subscription_payment_requests',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id'), nullable=False),
        sa.Column('requested_by_user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('plan', sa.String(10), nullable=False),
        sa.Column('months', sa.Integer(), nullable=False),
        sa.Column('amount_kes', sa.Numeric(12, 2), nullable=False),
        sa.Column('tier', sa.String(10), nullable=False),
        sa.Column('active_cows', sa.Integer(), nullable=False),
        sa.Column('price_table_date', sa.Date(), nullable=False),
        sa.Column('phone_masked', sa.String(20), nullable=False),
        sa.Column('phone_hash', sa.String(64), nullable=False),
        sa.Column('account_reference', sa.String(12), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('merchant_request_id', sa.String(64), nullable=True),
        sa.Column('checkout_request_id', sa.String(64), nullable=True),
        sa.Column('result_code', sa.String(20), nullable=True),
        sa.Column('mpesa_receipt', sa.String(32), nullable=True),
        sa.Column('paid_amount_kes', sa.Numeric(12, 2), nullable=True),
        sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ledger_entry_id', sa.Integer(), sa.ForeignKey('subscription_ledger_entries.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_queried_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('PENDING', 'PAID', 'FAILED', 'EXPIRED', 'AMOUNT_MISMATCH')",
                           name='ck_subscription_payment_requests_status'),
        sa.CheckConstraint("plan IN ('MONTHLY', 'YEARLY')", name='ck_subscription_payment_requests_plan'),
        sa.CheckConstraint('months > 0 AND amount_kes > 0', name='ck_subscription_payment_requests_amount'),
        sa.UniqueConstraint('checkout_request_id', name='subscription_payment_requests_checkout_request_id_key'),
        sa.UniqueConstraint('mpesa_receipt', name='subscription_payment_requests_mpesa_receipt_key'),
        sa.UniqueConstraint('ledger_entry_id', name='subscription_payment_requests_ledger_entry_id_key'),
    )
    op.create_index('ix_subscription_payment_requests_tenant_id', 'subscription_payment_requests', ['tenant_id'])
    op.create_index('uq_subscription_payment_requests_one_pending', 'subscription_payment_requests', ['tenant_id'],
                    unique=True, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('ix_subscription_payment_requests_status_created', 'subscription_payment_requests',
                    ['status', 'created_at'])


def downgrade():
    op.drop_index('ix_subscription_payment_requests_status_created', table_name='subscription_payment_requests')
    op.drop_index('uq_subscription_payment_requests_one_pending', table_name='subscription_payment_requests')
    op.drop_index('ix_subscription_payment_requests_tenant_id', table_name='subscription_payment_requests')
    op.drop_table('subscription_payment_requests')
