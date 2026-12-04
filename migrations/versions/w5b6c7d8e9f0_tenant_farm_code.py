"""The farm's short code (Phase 4).

Revision ID: w5b6c7d8e9f0
Revises: v4a5b6c7d8e9
Create Date: 2026-12-02

* New sequence tenant_farm_code_seq and column tenants.farm_code ('MS-0001', 'MS-0002', ...):
  the M-Pesa account reference for the farm's subscription. A new tenant takes the sequence's
  next number when it is inserted (app.models.tenant.format_farm_code sets the format).
* Existing tenants are backfilled in id order, then the column becomes NOT NULL and unique.

Only the new column is written. Downgrade drops the column, its constraint and the sequence.
"""
from alembic import op
import sqlalchemy as sa


revision = 'w5b6c7d8e9f0'
down_revision = 'v4a5b6c7d8e9'
branch_labels = None
depends_on = None

# Frozen copy of app.models.tenant.format_farm_code for row number ``n``: at least four digits
# (lpad alone would truncate a fifth). tests/test_farm_code.py checks the two agree.
CODE_SQL = "'MS-' || lpad(n::text, greatest(4, length(n::text)), '0')"


def upgrade():
    op.execute('CREATE SEQUENCE tenant_farm_code_seq')
    op.add_column('tenants', sa.Column('farm_code', sa.String(12), nullable=True))
    op.execute(f"""
        UPDATE tenants SET farm_code = numbered.code
        FROM (SELECT id, {CODE_SQL} AS code
              FROM (SELECT id, row_number() OVER (ORDER BY id) AS n FROM tenants) ordered) numbered
        WHERE tenants.id = numbered.id
    """)
    # The next new farm continues after the backfilled ones.
    op.execute("SELECT setval('tenant_farm_code_seq', (SELECT count(*) FROM tenants) + 1, false)")
    op.alter_column('tenants', 'farm_code', nullable=False)
    op.create_unique_constraint('uq_tenants_farm_code', 'tenants', ['farm_code'])


def downgrade():
    op.drop_constraint('uq_tenants_farm_code', 'tenants', type_='unique')
    op.drop_column('tenants', 'farm_code')
    op.execute('DROP SEQUENCE IF EXISTS tenant_farm_code_seq')
