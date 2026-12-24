"""Buyers (customers) keep their contact person, email, address and type.

Revision ID: ca08c9d0e1f2
Revises: ca07b8c9d0e1
Create Date: 2026-12-20

Four nullable columns on customers. No existing buyer changes: theirs are null, not a default nobody chose.
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca08c9d0e1f2'
down_revision = 'ca07b8c9d0e1'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('customers', sa.Column('contact_person', sa.String(length=120), nullable=True))
    op.add_column('customers', sa.Column('email', sa.String(length=120), nullable=True))
    op.add_column('customers', sa.Column('address', sa.String(length=255), nullable=True))
    op.add_column('customers', sa.Column('customer_type', sa.String(length=50), nullable=True))


def downgrade():
    for column in ('customer_type', 'address', 'email', 'contact_person'):
        op.drop_column('customers', column)
