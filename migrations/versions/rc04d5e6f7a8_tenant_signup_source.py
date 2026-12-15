"""Where a self-service sign-up came from, kept on the tenant.

Revision ID: rc04d5e6f7a8
Revises: a9f0b1c2d3e4
Create Date: 2026-12-13

* tenants gets five nullable text columns: signup_utm_source, signup_utm_medium,
  signup_utm_campaign, signup_referrer_host and signup_landing_path (at most 200 characters
  each), written once at registration (app/services/signup_source.py). Existing tenants keep
  them empty; nothing is backfilled.

Add-only. Downgrade drops the five columns.
"""
from alembic import op
import sqlalchemy as sa


revision = 'rc04d5e6f7a8'
down_revision = 'a9f0b1c2d3e4'
branch_labels = None
depends_on = None

COLUMNS = (
    'signup_utm_source',
    'signup_utm_medium',
    'signup_utm_campaign',
    'signup_referrer_host',
    'signup_landing_path',
)


def upgrade():
    with op.batch_alter_table('tenants') as batch:
        for name in COLUMNS:
            batch.add_column(sa.Column(name, sa.String(200), nullable=True))


def downgrade():
    with op.batch_alter_table('tenants') as batch:
        for name in reversed(COLUMNS):
            batch.drop_column(name)
