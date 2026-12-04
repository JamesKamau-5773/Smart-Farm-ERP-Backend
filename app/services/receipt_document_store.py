"""Stores and serves the customer copies of a receipt: one place that renders, fingerprints and
keeps them.

* The original: the PDF made when the receipt was issued (English), in receipts.document_content
  with its SHA-256. It never changes; it is served while the receipt is ISSUED, the request is
  in English and it was made with the current template.
* Every other copy (the other language, the current template for a receipt issued under an older
  one, the VOIDED copy) is rendered the first time it is needed, stored in receipt_documents
  with its own SHA-256, and served from there after. Nothing stored is ever rewritten.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy.dialects.postgresql import insert

from app import db
from app.models.finance import Receipt, ReceiptDocument
from app.services import receipt_audit, receipt_renderer
from app.utils.clock import utc_now


@dataclass(frozen=True)
class ReceiptCopy:
    content: bytes
    sha256: str
    variant: str
    language: str
    template_version: str

    def audit_details(self) -> dict:
        return {'variant': self.variant, 'language': self.language,
                'template_version': self.template_version, 'document_sha256': self.sha256}


def _fingerprint(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _is_original(receipt: Receipt, variant: str, language: str) -> bool:
    return (variant == 'ISSUED' and language == receipt_renderer.ISSUE_LANGUAGE
            and receipt.template_version == receipt_renderer.TEMPLATE_VERSION)


def _original(receipt: Receipt, performed_by: int | None) -> ReceiptCopy:
    rendered_now = receipt.document_content is None
    if rendered_now:
        # Issued without its PDF (the demo seed): the original is made once, on first request.
        receipt.document_content = receipt_renderer.pdf(receipt, receipt_renderer.ISSUE_LANGUAGE)
        receipt.document_sha256 = _fingerprint(receipt.document_content)
    copy = _as_copy(receipt.document_content, receipt.document_sha256, 'ISSUED', receipt_renderer.ISSUE_LANGUAGE,
                    receipt.template_version)
    if rendered_now:
        receipt_audit.record(receipt, 'DOCUMENT_RENDERED', performed_by, details=copy.audit_details())
    return copy


def _as_copy(content, sha256, variant, language, template_version) -> ReceiptCopy:
    return ReceiptCopy(bytes(content), sha256, variant, language, template_version)


def _stored(receipt: Receipt, variant: str, language: str) -> ReceiptDocument | None:
    return ReceiptDocument.query.filter_by(
        tenant_id=receipt.tenant_id, receipt_id=receipt.id, variant=variant, language=language,
        template_version=receipt_renderer.TEMPLATE_VERSION,
    ).first()


def _store(receipt: Receipt, variant: str, language: str, performed_by: int | None) -> ReceiptDocument:
    content = receipt_renderer.pdf(receipt, language)
    sha256 = _fingerprint(content)
    inserted = db.session.execute(insert(ReceiptDocument).values(
        tenant_id=receipt.tenant_id, receipt_id=receipt.id, variant=variant, language=language,
        template_version=receipt_renderer.TEMPLATE_VERSION, content=content, sha256=sha256,
        created_at=utc_now(), created_by=performed_by,
    ).on_conflict_do_nothing(constraint='uq_receipt_documents_copy').returning(ReceiptDocument.id)).scalar()
    if inserted is not None:
        receipt_audit.record(receipt, 'DOCUMENT_RENDERED', performed_by, details=_as_copy(
            b'', sha256, variant, language, receipt_renderer.TEMPLATE_VERSION).audit_details())
    # Another request may have stored it first: serve that one, so every download matches it.
    return _stored(receipt, variant, language)


def copy_for(receipt: Receipt, language: str, performed_by: int | None = None) -> ReceiptCopy:
    """The customer copy to serve now: VOIDED once the receipt is voided, else ISSUED; in ``language``."""
    variant = receipt.status
    if _is_original(receipt, variant, language):
        return _original(receipt, performed_by)
    document = _stored(receipt, variant, language) or _store(receipt, variant, language, performed_by)
    return _as_copy(document.content, document.sha256, document.variant, document.language, document.template_version)


def fingerprints(receipt: Receipt) -> list[dict]:
    """Every copy kept for this receipt, the original first, with its SHA-256 (no content)."""
    copies = [{'variant': 'ISSUED', 'language': receipt_renderer.ISSUE_LANGUAGE, 'original': True,
               'template_version': receipt.template_version, 'sha256': receipt.document_sha256,
               'created_at': receipt.issued_at.isoformat() if receipt.issued_at else None}] \
        if receipt.document_sha256 else []
    rows = ReceiptDocument.query.filter_by(tenant_id=receipt.tenant_id, receipt_id=receipt.id) \
        .order_by(ReceiptDocument.id).with_entities(
            ReceiptDocument.variant, ReceiptDocument.language, ReceiptDocument.template_version,
            ReceiptDocument.sha256, ReceiptDocument.created_at).all()
    return copies + [{'variant': row.variant, 'language': row.language, 'original': False,
                      'template_version': row.template_version, 'sha256': row.sha256,
                      'created_at': row.created_at.isoformat()} for row in rows]
