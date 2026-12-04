"""Stored customer copies (receipt_document_store): the original stays exactly as issued; the voided
copy, other languages and current-template copies of older receipts are each stored once, with
their fingerprint, and served from then on."""
import hashlib
from decimal import Decimal

from sqlalchemy import update

from app import db
from app.models.finance import Receipt, ReceiptAuditLog, ReceiptDocument, TransactionCategory
from app.models.user import Role
from app.services import receipt_renderer
from app.services.payment_service import PaymentService
from app.services.receipt_service import ReceiptService
from tests.base import BaseTestCase
from tests.factories import make_customer


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ReceiptCopiesTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        customer = make_customer(tenant=self.tenant, account_balance=Decimal('1000'))
        db.session.commit()
        _, transaction = PaymentService.record_customer_payment(
            tenant_id=self.tenant_id, customer_id=customer.id, amount=250, reference_code='QK1')
        self.receipt_id = transaction.receipt.id
        self.original = bytes(transaction.receipt.document_content)
        self.original_sha = transaction.receipt.document_sha256

    def _pdf(self, query='', **headers):
        return self.client.get(f'/api/finance/receipts/{self.receipt_id}/pdf{query}', headers={**self.headers, **headers})

    def _receipt(self) -> Receipt:
        db.session.expire_all()
        return db.session.get(Receipt, self.receipt_id)

    def _actions(self):
        return [log.action for log in ReceiptAuditLog.query.filter_by(receipt_id=self.receipt_id).order_by(ReceiptAuditLog.id)]

    def test_english_while_issued_serves_the_original(self):
        response = self._pdf()
        self.assertEqual((response.status_code, response.data), (200, self.original))
        self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
        self.assertEqual(ReceiptDocument.query.count(), 0)

    def test_void_stores_a_voided_copy_and_archives_the_original_unchanged(self):
        voided = self.client.post(f'/api/finance/receipts/{self.receipt_id}/void', headers=self.headers,
                                  json={'void_reason': 'Paid twice by mistake'})
        self.assertEqual(voided.status_code, 200)
        receipt = self._receipt()
        self.assertEqual((bytes(receipt.document_content), receipt.document_sha256), (self.original, self.original_sha))

        copy = ReceiptDocument.query.filter_by(receipt_id=self.receipt_id).one()
        self.assertEqual((copy.variant, copy.language, copy.template_version), ('VOIDED', 'en', '4'))
        self.assertEqual(copy.sha256, _sha(copy.content))
        void_log = ReceiptAuditLog.query.filter_by(receipt_id=self.receipt_id, action='VOIDED').one()
        self.assertEqual(void_log.details['voided_document_sha256'], copy.sha256)

        served = self._pdf()
        self.assertEqual(served.data, bytes(copy.content))
        self.assertNotEqual(_sha(served.data), self.original_sha)
        html = receipt_renderer.html(receipt, 'en')
        self.assertIn('Voided on', html)
        self.assertNotIn('Paid twice', html)

        # Kiswahili after the void: the voided copy in Kiswahili, made once.
        sw = self._pdf('?lang=sw')
        self.assertEqual(sw.data, self._pdf('?lang=sw').data)
        self.assertEqual(ReceiptDocument.query.filter_by(variant='VOIDED', language='sw').count(), 1)

    def test_each_language_is_stored_once_with_its_fingerprint(self):
        first = self._pdf('?lang=sw')
        second = self._pdf('?lang=sw')
        self.assertEqual(first.headers['Content-Language'], 'sw')
        self.assertEqual(first.data, second.data)
        copy = ReceiptDocument.query.filter_by(receipt_id=self.receipt_id).one()
        self.assertEqual((copy.variant, copy.language, copy.sha256), ('ISSUED', 'sw', _sha(first.data)))
        self.assertEqual(self._actions().count('DOCUMENT_RENDERED'), 1)
        downloaded = ReceiptAuditLog.query.filter_by(receipt_id=self.receipt_id, action='DOWNLOADED').all()
        self.assertEqual([log.details['document_sha256'] for log in downloaded], [copy.sha256, copy.sha256])

    def test_language_falls_back_to_accept_language_then_english(self):
        self.assertEqual(self._pdf(**{'Accept-Language': 'sw-KE,sw;q=0.9'}).headers['Content-Language'], 'sw')
        self.assertEqual(self._pdf('?lang=fr', **{'Accept-Language': 'fr'}).headers['Content-Language'], 'en')
        self.assertEqual(self._pdf('?lang=en', **{'Accept-Language': 'sw'}).data, self.original)

    def test_the_receipt_lists_every_copy_and_its_fingerprint(self):
        self._pdf('?lang=sw')
        documents = self.client.get(f'/api/finance/receipts/{self.receipt_id}', headers=self.headers).get_json()['documents']
        self.assertEqual([(d['variant'], d['language'], d['original']) for d in documents],
                         [('ISSUED', 'en', True), ('ISSUED', 'sw', False)])
        self.assertEqual(documents[0]['sha256'], self.original_sha)
        self.assertNotIn('content', documents[1])

    def test_a_receipt_from_an_older_template_gets_a_new_copy_and_keeps_its_original(self):
        db.session.execute(update(Receipt).where(Receipt.id == self.receipt_id).values(template_version='3'))
        db.session.commit()
        served = self._pdf()
        copy = ReceiptDocument.query.filter_by(receipt_id=self.receipt_id).one()
        self.assertEqual((copy.variant, copy.language, copy.template_version), ('ISSUED', 'en', '4'))
        self.assertEqual(served.data, bytes(copy.content))
        receipt = self._receipt()
        self.assertEqual((receipt.template_version, receipt.document_sha256), ('3', self.original_sha))

    def test_nothing_stored_can_be_changed(self):
        self._pdf('?lang=sw')
        receipt = self._receipt()
        for field, value in (('document_content', b'%PDF-forged'), ('document_sha256', '0' * 64), ('template_version', '5')):
            setattr(receipt, field, value)
            with self.assertRaises(ValueError):
                db.session.commit()
            db.session.rollback()
        copy = ReceiptDocument.query.one()
        copy.content = b'%PDF-forged'
        with self.assertRaises(ValueError):
            db.session.commit()
        db.session.rollback()
        db.session.delete(ReceiptDocument.query.one())
        with self.assertRaises(ValueError):
            db.session.commit()
        db.session.rollback()

    def test_another_tenant_gets_nothing_and_no_copy_is_made(self):
        other = self.create_tenant(name='Other Tenant')
        db.session.commit()
        self.create_user(username='other-farmer', password='password', role=Role.FARMER, tenant=other)
        login = self.client.post('/api/auth/login', json={'username': 'other-farmer', 'password': 'password'})
        headers = {'Authorization': f"Bearer {login.get_json()['access_token']}"}
        response = self.client.get(f'/api/finance/receipts/{self.receipt_id}/pdf?lang=sw', headers=headers)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(ReceiptDocument.query.count(), 0)

    def test_a_receipt_issued_without_its_pdf_gets_its_original_on_first_download(self):
        customer = make_customer(tenant=self.tenant, name='Demo customer', phone_number='0712000200')
        db.session.commit()
        transaction = PaymentService.create_payment_transaction(
            tenant_id=self.tenant_id, customer_id=customer.id, amount=Decimal('80'), reference_code='QK2',
            category=TransactionCategory.PAYMENT)
        db.session.flush()
        receipt = ReceiptService.issue(transaction, render_document=False)
        db.session.commit()
        self.receipt_id = receipt.id
        response = self._pdf()
        receipt = self._receipt()
        self.assertEqual(receipt.document_sha256, _sha(response.data))
        self.assertIn('DOCUMENT_RENDERED', self._actions())
        self.assertEqual(self._pdf().data, response.data)
