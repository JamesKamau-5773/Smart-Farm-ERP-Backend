"""Issued receipt PDFs can no longer be restyled: the original stays exactly as it was issued.

Revision ID: rc03c4d5e6f7
Revises: rc02b3c4d5e6
Create Date: 2026-12-04

The receipt trigger (prevent_receipt_mutation) allowed one more change than issue, first render and
void: rewriting the stored PDF in a newer template while ``app.allow_receipt_document_restyle`` was
on (scripts/upgrade_receipt_pdfs.py). New-template copies are now written to receipt_documents
instead, so that exception is removed and the original PDF and its fingerprint can never change.
Every other rule (first render of a receipt issued without its PDF, ISSUED to VOIDED, the demo
purge) is unchanged.

Like p8a9b0c1d2e3, this only replaces the function where it exists; databases built from the
squashed initial schema have no receipt triggers and are left alone. Downgrade restores the
p8a9b0c1d2e3 function, restyle exception included.
"""
from alembic import op

revision = 'rc03c4d5e6f7'
down_revision = 'rc02b3c4d5e6'
branch_labels = None
depends_on = None

_DEMO_PURGE = """
                IF current_setting('app.purging_demo_tenant', true) = OLD.tenant_id::text
                   AND EXISTS (SELECT 1 FROM tenants WHERE id = OLD.tenant_id AND is_demo) THEN
                    RETURN OLD;
                END IF;"""

_RULES_WITHOUT_RESTYLE = """
            IF OLD.document_content IS NULL
               AND NEW.document_content IS NOT NULL
               AND NEW.document_sha256 IS NOT NULL
               AND NEW.tenant_id = OLD.tenant_id
               AND NEW.transaction_id = OLD.transaction_id
               AND NEW.snapshot::jsonb = OLD.snapshot::jsonb
               AND NEW.receipt_number = OLD.receipt_number
               AND NEW.status = OLD.status THEN
                RETURN NEW;
            END IF;
            IF OLD.status = 'ISSUED'
               AND NEW.status = 'VOIDED'
               AND NEW.voided_at IS NOT NULL
               AND NEW.voided_by IS NOT NULL
               AND NULLIF(BTRIM(NEW.void_reason), '') IS NOT NULL
               AND NEW.snapshot::jsonb = OLD.snapshot::jsonb
               AND NEW.receipt_number = OLD.receipt_number
               AND NEW.tenant_id = OLD.tenant_id
               AND NEW.transaction_id = OLD.transaction_id
               AND NEW.farm_id IS NOT DISTINCT FROM OLD.farm_id
               AND NEW.currency = OLD.currency
               AND NEW.template_version = OLD.template_version
               AND NEW.document_content IS NOT DISTINCT FROM OLD.document_content
               AND NEW.document_sha256 IS NOT DISTINCT FROM OLD.document_sha256 THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'Issued receipts are immutable';"""

_RULES_WITH_RESTYLE = """
            IF OLD.document_content IS NULL
               AND NEW.document_content IS NOT NULL
               AND NEW.document_sha256 IS NOT NULL
               AND NEW.tenant_id = OLD.tenant_id
               AND NEW.transaction_id = OLD.transaction_id
               AND NEW.snapshot::jsonb = OLD.snapshot::jsonb
               AND NEW.receipt_number = OLD.receipt_number
               AND NEW.status = OLD.status THEN
                RETURN NEW;
            END IF;
            IF current_setting('app.allow_receipt_document_restyle', true) = 'on'
               AND NEW.tenant_id = OLD.tenant_id
               AND NEW.transaction_id = OLD.transaction_id
               AND NEW.snapshot::jsonb = OLD.snapshot::jsonb
               AND NEW.receipt_number = OLD.receipt_number
               AND NEW.status = OLD.status
               AND NEW.farm_id IS NOT DISTINCT FROM OLD.farm_id
               AND NEW.currency = OLD.currency
               AND NEW.voided_at IS NOT DISTINCT FROM OLD.voided_at
               AND NEW.voided_by IS NOT DISTINCT FROM OLD.voided_by
               AND NEW.void_reason IS NOT DISTINCT FROM OLD.void_reason
               AND NEW.template_version IS DISTINCT FROM OLD.template_version
               AND NEW.document_content IS NOT NULL
               AND NEW.document_sha256 IS NOT NULL THEN
                RETURN NEW;
            END IF;
            IF OLD.status = 'ISSUED'
               AND NEW.status = 'VOIDED'
               AND NEW.voided_at IS NOT NULL
               AND NEW.voided_by IS NOT NULL
               AND NULLIF(BTRIM(NEW.void_reason), '') IS NOT NULL
               AND NEW.snapshot::jsonb = OLD.snapshot::jsonb
               AND NEW.receipt_number = OLD.receipt_number
               AND NEW.tenant_id = OLD.tenant_id
               AND NEW.transaction_id = OLD.transaction_id
               AND NEW.farm_id IS NOT DISTINCT FROM OLD.farm_id
               AND NEW.currency = OLD.currency
               AND NEW.template_version = OLD.template_version
               AND NEW.document_content IS NOT DISTINCT FROM OLD.document_content
               AND NEW.document_sha256 IS NOT DISTINCT FROM OLD.document_sha256 THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'Issued receipts are immutable';"""


def _receipt_function(rules: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION prevent_receipt_mutation() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN{_DEMO_PURGE}
                RAISE EXCEPTION 'Issued receipts cannot be deleted';
            END IF;{rules}
        END;
        $$ LANGUAGE plpgsql;
    """


def _replace_if_present(sql: str) -> None:
    op.execute(f"""
        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'prevent_receipt_mutation') THEN
                EXECUTE $sql${sql}$sql$;
            END IF;
        END
        $outer$;
    """)


def upgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    _replace_if_present(_receipt_function(_RULES_WITHOUT_RESTYLE))


def downgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    _replace_if_present(_receipt_function(_RULES_WITH_RESTYLE))
