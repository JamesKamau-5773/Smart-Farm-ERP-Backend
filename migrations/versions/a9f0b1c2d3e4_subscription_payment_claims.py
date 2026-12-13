"""Subscription payment claims: M-Pesa paid outside the app, confirmed by the platform admin.

Revision ID: a9f0b1c2d3e4
Revises: rc03c4d5e6f7
Create Date: 2026-12-13

* New table subscription_payment_claims: a farm's M-Pesa confirmation code for a subscription
  paid by Send Money, Buy Goods or paybill (while in-app M-Pesa is paused), the quote frozen when
  it was made, and the platform admin's decision. Approval writes the ledger PAYMENT; a claim
  never credits time by itself.

Add-only: no existing row changes. Downgrade drops the table.
"""
from alembic import op
import sqlalchemy as sa


revision = 'a9f0b1c2d3e4'
down_revision = 'rc03c4d5e6f7'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'subscription_payment_claims',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id'), nullable=False),
        sa.Column('submitted_by_user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('plan', sa.String(10), nullable=False),
        sa.Column('months', sa.Integer(), nullable=False),
        sa.Column('amount_kes', sa.Numeric(12, 2), nullable=False),
        sa.Column('quoted_amount_kes', sa.Numeric(12, 2), nullable=False),
        sa.Column('tier', sa.String(10), nullable=False),
        sa.Column('active_cows', sa.Integer(), nullable=False),
        sa.Column('price_table_date', sa.Date(), nullable=False),
        sa.Column('mpesa_code', sa.String(32), nullable=False),
        sa.Column('paid_on', sa.Date(), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('decided_by_user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reject_reason', sa.Text(), nullable=True),
        sa.Column('ledger_entry_id', sa.Integer(), sa.ForeignKey('subscription_ledger_entries.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED')", name='ck_subscription_payment_claims_status'),
        sa.CheckConstraint("plan IN ('MONTHLY', 'YEARLY')", name='ck_subscription_payment_claims_plan'),
        sa.CheckConstraint('months > 0 AND amount_kes > 0', name='ck_subscription_payment_claims_amount'),
        sa.UniqueConstraint('ledger_entry_id', name='subscription_payment_claims_ledger_entry_id_key'),
    )
    op.create_index('ix_subscription_payment_claims_tenant_id', 'subscription_payment_claims', ['tenant_id'])
    op.create_index('uq_subscription_payment_claims_one_pending', 'subscription_payment_claims', ['tenant_id'],
                    unique=True, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('uq_subscription_payment_claims_code', 'subscription_payment_claims', ['mpesa_code'],
                    unique=True, postgresql_where=sa.text("status <> 'REJECTED'"))
    op.create_index('ix_subscription_payment_claims_status_created', 'subscription_payment_claims',
                    ['status', 'created_at'])


def downgrade():
    op.drop_table('subscription_payment_claims')
