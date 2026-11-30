"""The subscription ledger (Phase 2).

Revision ID: u3f4a5b6c7d8
Revises: t2e3f4a5b6c7
Create Date: 2026-11-27

* New table subscription_ledger_entries: one append-only list of entries per tenant (trial
  grant, payment, comp, revocation, refund note). A trigger refuses UPDATE and DELETE.

No existing row is written or changed: farms created before this revision have no trial grant
and get the derived trial (30 days from SUBSCRIPTION_LAUNCH_DATE). With SUBSCRIPTION_LAUNCH_DATE
unset nothing reads the table. Downgrade drops the trigger, its function and the table (and any
entries recorded).
"""
from alembic import op
import sqlalchemy as sa


revision = 'u3f4a5b6c7d8'
down_revision = 't2e3f4a5b6c7'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'subscription_ledger_entries',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id'), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('days', sa.Integer(), nullable=True),
        sa.Column('months', sa.Integer(), nullable=True),
        sa.Column('amount_kes', sa.Numeric(12, 2), nullable=True),
        sa.Column('quoted_amount_kes', sa.Numeric(12, 2), nullable=True),
        sa.Column('tier', sa.String(10), nullable=True),
        sa.Column('active_cows', sa.Integer(), nullable=True),
        sa.Column('price_table_date', sa.Date(), nullable=True),
        sa.Column('reference', sa.String(64), nullable=True),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('revokes_entry_id', sa.Integer(), sa.ForeignKey('subscription_ledger_entries.id'),
                  nullable=True, unique=True),
        sa.Column('trial_phone_hash', sa.String(64), nullable=True),
        sa.Column('effective_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('TRIAL_GRANT', 'PAYMENT', 'COMP', 'REVOCATION', 'REFUND_NOTE')",
            name='ck_subscription_ledger_kind',
        ),
        sa.CheckConstraint('days IS NULL OR days >= 0', name='ck_subscription_ledger_days'),
        sa.CheckConstraint('months IS NULL OR months > 0', name='ck_subscription_ledger_months'),
        sa.CheckConstraint('amount_kes IS NULL OR amount_kes >= 0', name='ck_subscription_ledger_amount'),
    )
    op.create_index('ix_subscription_ledger_entries_tenant_id', 'subscription_ledger_entries', ['tenant_id'])
    op.create_index('ix_subscription_ledger_entries_trial_phone_hash', 'subscription_ledger_entries',
                    ['trial_phone_hash'])
    op.create_index('ix_subscription_ledger_tenant_effective', 'subscription_ledger_entries',
                    ['tenant_id', 'effective_at', 'id'])
    op.create_index('uq_subscription_ledger_one_trial', 'subscription_ledger_entries', ['tenant_id'],
                    unique=True, postgresql_where=sa.text("kind = 'TRIAL_GRANT'"))
    op.execute("""
        CREATE FUNCTION subscription_ledger_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'subscription_ledger_entries is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER trg_subscription_ledger_append_only
        BEFORE UPDATE OR DELETE ON subscription_ledger_entries
        FOR EACH ROW EXECUTE FUNCTION subscription_ledger_append_only()
    """)


def downgrade():
    op.execute('DROP TRIGGER IF EXISTS trg_subscription_ledger_append_only ON subscription_ledger_entries')
    op.execute('DROP FUNCTION IF EXISTS subscription_ledger_append_only()')
    op.drop_index('uq_subscription_ledger_one_trial', table_name='subscription_ledger_entries')
    op.drop_index('ix_subscription_ledger_tenant_effective', table_name='subscription_ledger_entries')
    op.drop_index('ix_subscription_ledger_entries_trial_phone_hash', table_name='subscription_ledger_entries')
    op.drop_index('ix_subscription_ledger_entries_tenant_id', table_name='subscription_ledger_entries')
    op.drop_table('subscription_ledger_entries')
