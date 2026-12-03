"""Receipt copies: every customer copy after the original, each stored and fingerprinted once.

Revision ID: x6c7d8e9f0a1
Revises: w5b6c7d8e9f0
Create Date: 2026-12-04

* New table receipt_documents: one PDF per receipt, variant (ISSUED or VOIDED), language (en, sw)
  and template version, with its SHA-256. A Kiswahili copy, a copy in the current template of a
  receipt issued under an older one, and the voided copy are written here the first time they are
  needed and served from here after. The original issued PDF stays in receipts.document_content,
  unchanged.
* Rows are append-only: trigger receipt_documents_immutable refuses every UPDATE and DELETE, except
  the daily demo refresh deleting the demo tenant's own rows (the rule receipts already follow).

No existing row is written or changed. Downgrade drops the trigger, its function and the table
(and every copy made since; the originals are untouched).
"""
from alembic import op
import sqlalchemy as sa


revision = 'x6c7d8e9f0a1'
down_revision = 'w5b6c7d8e9f0'
branch_labels = None
depends_on = None

_FUNCTION = """
    CREATE OR REPLACE FUNCTION prevent_receipt_document_mutation() RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'DELETE'
           AND current_setting('app.purging_demo_tenant', true) = OLD.tenant_id::text
           AND EXISTS (SELECT 1 FROM tenants WHERE id = OLD.tenant_id AND is_demo) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'Receipt copies are append-only';
    END;
    $$ LANGUAGE plpgsql;
"""


def upgrade():
    op.create_table(
        'receipt_documents',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('tenant_id', sa.Integer(), sa.ForeignKey('tenants.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('receipt_id', sa.Integer(), sa.ForeignKey('receipts.id', ondelete='CASCADE'), nullable=False),
        sa.Column('variant', sa.String(length=10), nullable=False),
        sa.Column('language', sa.String(length=5), nullable=False),
        sa.Column('template_version', sa.String(length=20), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.UniqueConstraint('receipt_id', 'variant', 'language', 'template_version', name='uq_receipt_documents_copy'),
    )
    op.create_index('ix_receipt_documents_tenant_id', 'receipt_documents', ['tenant_id'])
    op.create_index('ix_receipt_documents_receipt_id', 'receipt_documents', ['receipt_id'])
    if op.get_bind().dialect.name == 'postgresql':
        op.execute(_FUNCTION)
        op.execute("""
            CREATE TRIGGER receipt_documents_immutable
            BEFORE UPDATE OR DELETE ON receipt_documents
            FOR EACH ROW EXECUTE FUNCTION prevent_receipt_document_mutation();
        """)


def downgrade():
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('DROP TRIGGER IF EXISTS receipt_documents_immutable ON receipt_documents')
        op.execute('DROP FUNCTION IF EXISTS prevent_receipt_document_mutation()')
    op.drop_index('ix_receipt_documents_receipt_id', table_name='receipt_documents')
    op.drop_index('ix_receipt_documents_tenant_id', table_name='receipt_documents')
    op.drop_table('receipt_documents')
