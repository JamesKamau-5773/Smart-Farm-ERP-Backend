"""GET /api/finance/receipts/<id>/preview: the HTML page the customer PDF is printed from, for the
app's receipt modal, and the audit trail of previews, downloads and shares."""
from decimal import Decimal

from flask_jwt_extended import create_access_token

from app import db
from app.models.finance import ReceiptAuditLog, ReceiptDocument
from app.models.user import Role
from app.services import receipt_renderer
from app.services.page_access import ROLE_DEFAULT_PAGE_ACCESS
from app.services.payment_service import PaymentService
from app.services.pdf_renderer import PdfRenderer
from app.utils.jwt_payload import public_tenant_id
from tests.base import BaseTestCase
from tests.factories import make_customer, make_tenant


class ReceiptPreviewTestCase(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.headers = self.get_auth_headers(Role.FARMER)
        customer = make_customer(tenant=self.tenant, account_balance=Decimal('1000'))
        db.session.commit()
        _, transaction = PaymentService.record_customer_payment(
            tenant_id=self.tenant_id, customer_id=customer.id, amount=250, reference_code='QK1', description='Milk')
        self.receipt_id = transaction.receipt.id
        self.url = f'/api/finance/receipts/{self.receipt_id}'

    def _audit(self):
        return [(log.action, log.details) for log in
                ReceiptAuditLog.query.filter_by(receipt_id=self.receipt_id).order_by(ReceiptAuditLog.id)][1:]

    def test_preview_and_pdf_are_built_from_the_same_template(self):
        for language in ('en', 'sw'):
            preview = self.client.get(f'{self.url}/preview?lang={language}', headers=self.headers)
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.mimetype, 'text/html')
            pdf = self.client.get(f'{self.url}/pdf?lang={language}', headers=self.headers)
            # The stored PDF is exactly what printing the previewed HTML gives.
            self.assertEqual(pdf.data, PdfRenderer.single_page(preview.get_data(as_text=True), receipt_renderer.PAGE_WIDTH_MM))
        self.assertIn('Risiti ya malipo', self.client.get(f'{self.url}/preview?lang=sw', headers=self.headers).get_data(as_text=True))

    def test_preview_headers_suit_a_sandboxed_iframe_and_revalidate(self):
        preview = self.client.get(f'{self.url}/preview', headers={**self.headers, 'Accept-Language': 'sw'})
        self.assertEqual(preview.headers['Content-Language'], 'sw')
        self.assertEqual(preview.headers['Cache-Control'], 'private, no-cache')
        self.assertIn('Accept-Language', preview.headers['Vary'])
        self.assertEqual(preview.headers['X-Content-Type-Options'], 'nosniff')
        csp = preview.headers['Content-Security-Policy']
        for directive in ("default-src 'none'", "style-src 'unsafe-inline'", 'img-src data:', 'sandbox'):
            self.assertIn(directive, csp)
        self.assertNotIn('<script', preview.get_data(as_text=True))
        etag = preview.headers['ETag']
        again = self.client.get(f'{self.url}/preview?lang=sw', headers={**self.headers, 'If-None-Match': etag})
        self.assertEqual(again.status_code, 304)

        self.client.post(f'{self.url}/void', headers=self.headers, json={'void_reason': 'Entered twice'})
        voided = self.client.get(f'{self.url}/preview?lang=sw', headers={**self.headers, 'If-None-Match': etag})
        self.assertEqual(voided.status_code, 200)
        self.assertIn('IMEBATILISHWA', voided.get_data(as_text=True))
        self.assertNotIn('Entered twice', voided.get_data(as_text=True))

    def test_preview_download_and_share_are_audited_without_personal_data(self):
        self.client.get(f'{self.url}/preview?lang=sw', headers=self.headers)
        self.client.get(f'{self.url}/pdf', headers=self.headers)
        self.client.get(f'{self.url}/pdf?purpose=share&lang=sw', headers=self.headers)
        audit = [entry for entry in self._audit() if entry[0] != 'DOCUMENT_RENDERED']
        self.assertEqual([action for action, _ in audit], ['PREVIEWED', 'DOWNLOADED', 'SHARED'])
        self.assertEqual(audit[0][1], {'language': 'sw', 'variant': 'ISSUED'})
        self.assertEqual((audit[1][1]['language'], audit[2][1]['language']), ('en', 'sw'))
        for _, details in audit:
            self.assertLessEqual(set(details), {'language', 'variant', 'template_version', 'document_sha256'})

    def test_another_tenant_cannot_preview(self):
        other = make_tenant(name='Other Tenant')
        db.session.commit()
        self.create_user(username='other-farmer', password='password', role=Role.FARMER, tenant=other)
        login = self.client.post('/api/auth/login', json={'username': 'other-farmer', 'password': 'password'})
        headers = {'Authorization': f"Bearer {login.get_json()['access_token']}"}
        self.assertEqual(self.client.get(f'{self.url}/preview', headers=headers).status_code, 404)
        self.assertEqual(self._audit(), [])
        self.assertEqual(ReceiptDocument.query.count(), 0)


class ReceiptPreviewAccessTestCase(BaseTestCase):
    """The preview is new, so tests/fixtures/access_matrix.json has no "before" for it. It answers
    exactly like GET /receipts/<id> (whose before is recorded there), role by role, with and
    without the finance page."""

    ROLES = [Role.FARMER, Role.ADMIN, Role.FARM_ADMIN, Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND,
             Role.VET, Role.CUSTOMER]

    def test_preview_allows_whoever_the_receipt_route_allows(self):
        client = self.app.test_client(use_cookies=False)
        for role in self.ROLES:
            user = self.create_user(username=f'u_{role.lower()}', password='password', role=role)
            token = create_access_token(identity=str(user.id), additional_claims={
                'tenant_id': public_tenant_id(user.tenant_id), 'token_version': user.token_version or 0})
            headers = {'Authorization': f'Bearer {token}'}
            defaults = set(ROLE_DEFAULT_PAGE_ACCESS.get(user.role, []))
            for case, pages in (('default', None), ('finance_granted', sorted(defaults | {'finance'})),
                                ('finance_removed', sorted(defaults - {'finance'}))):
                user.page_access = pages
                db.session.commit()
                answers = {path: client.get(f'/api/finance/receipts/999{path}', headers=headers).status_code
                           for path in ('', '/pdf', '/preview')}
                self.assertNotIn(500, answers.values(), (role, case))
                self.assertEqual(len({status == 403 for status in answers.values()}), 1, (role, case, answers))
