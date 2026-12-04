"""The customer receipt (templates/pdf/receipt.html via receipt_view): what it shows, in English and
Kiswahili, on one page 100 mm wide. The PDF is printed from this HTML, so the HTML is checked."""
from datetime import datetime, timezone
from urllib.parse import unquote

from app import db
from app.models.finance import Receipt
from app.models.user import Role
from app.services import receipt_renderer
from app.services.pdf_renderer import PdfRenderer
from app.utils.filenames import safe_filename
from tests.base import BaseTestCase

FULL = {
    'tenant': {'name': 'Kamau Dairy Tenant', 'registration_number': 'REG-99'},
    'farm': {'name': 'Kamau Dairy', 'receipt_phone': '+254712345678'},
    'category': 'Milk Sale',
    'amount': 1250.5,
    'counterparty_name': 'Mama Njeri',
    'payment_method': 'mpesa',
    'payment_reference': 'QK12AB',
    'transaction_date': '2026-10-22T14:58:00+00:00',
    'description': 'August milk',
    'note': 'August milk',
    'balance_after': 600.0,
}
BARE = {'farm': {'name': 'Kamau Dairy'}, 'amount': 300.0, 'transaction_date': None}


def _receipt(snapshot, **fields):
    values = {'receipt_number': 'RCPT-2026-000123', 'status': 'ISSUED', 'currency': 'KES',
              'document_sha256': 'a' * 64, 'snapshot': snapshot}
    values.update(fields)
    return Receipt(**values)


class ReceiptTemplateTestCase(BaseTestCase):

    def test_english_shows_every_field_that_has_a_value(self):
        html = receipt_renderer.html(_receipt(FULL), 'en')
        for text in ('lang="en"', 'Kamau Dairy', 'Tel. 0712 345678', 'Payment receipt', 'Total received',
                     'KES 1,250.50', 'Received from', 'Mama Njeri', 'M-Pesa', 'QK12AB',
                     'Transaction date', '22 Oct 2026, 5:58 PM', 'Description', 'August milk',
                     'Balance owed', 'KES 600.00', 'Receipt no.', 'RCPT-2026-000123', 'Made with Maziwa Smart'):
            self.assertIn(text, html)

    def test_kiswahili_renders_from_the_same_template(self):
        html = receipt_renderer.html(_receipt(FULL), 'sw')
        for text in ('lang="sw"', 'Risiti ya malipo', 'Simu 0712 345678', 'Jumla iliyopokelewa',
                     'Imepokelewa kutoka', 'Kumbukumbu', 'Tarehe ya muamala', '22 Okt 2026, 17:58',
                     'Salio linalodaiwa', 'Nambari ya risiti', 'Imetengenezwa kwa Maziwa Smart'):
            self.assertIn(text, html)
        self.assertNotIn('Total received', html)

    def test_the_removed_parts_are_gone(self):
        html = receipt_renderer.html(_receipt(FULL), 'en')
        # No Issued badge or issued-time line, category, tenant name, registration or fingerprint.
        for text in ('Issued', 'Milk Sale', 'Category', 'Kamau Dairy Tenant', 'REG-99', 'SHA-256', 'a' * 64,
                     'fingerprint', 'Template'):
            self.assertNotIn(text, html)

    def test_empty_fields_are_hidden_not_printed_as_placeholders(self):
        html = receipt_renderer.html(_receipt(BARE), 'en')
        for text in ('Received from', 'Method', 'Reference', 'Transaction date', 'Description',
                     'Balance owed', 'Credit on account', 'Tel.', 'Not recorded', 'None'):
            self.assertNotIn(text, html)
        for text in ('Kamau Dairy', 'KES 300.00', 'RCPT-2026-000123'):
            self.assertIn(text, html)

    def test_phone_shows_only_when_set(self):
        self.assertIn('Tel. 0712 345678', receipt_renderer.html(_receipt(FULL), 'en'))
        no_phone = {**FULL, 'farm': {'name': 'Kamau Dairy', 'receipt_phone': None}}
        self.assertNotIn('Tel.', receipt_renderer.html(_receipt(no_phone), 'en'))

    def test_zero_balance_is_shown_and_a_negative_one_reads_as_credit(self):
        self.assertIn('KES 0.00', receipt_renderer.html(_receipt({**FULL, 'balance_after': 0.0}), 'en'))
        credit = receipt_renderer.html(_receipt({**FULL, 'balance_after': -50.0}), 'en')
        self.assertIn('Credit on account', credit)
        self.assertIn('KES 50.00', credit)
        self.assertNotIn('Balance owed', credit)
        self.assertIn('Salio la ziada kwenye akaunti', receipt_renderer.html(_receipt({**FULL, 'balance_after': -50.0}), 'sw'))

    def test_older_receipts_print_only_a_description_the_farmer_typed(self):
        legacy = {key: value for key, value in FULL.items() if key != 'note'}
        self.assertIn('August milk', receipt_renderer.html(_receipt(legacy), 'en'))
        generated = receipt_renderer.html(_receipt({**legacy, 'description': 'Payment from buyer #12'}), 'en')
        self.assertNotIn('Payment from buyer', generated)
        self.assertNotIn('Description', generated)

    def test_void_shows_a_banner_with_the_date_and_never_the_reason(self):
        voided = _receipt(FULL, status='VOIDED', void_reason='Customer disputed the amount',
                          voided_at=datetime(2026, 10, 23, 6, 0, tzinfo=timezone.utc))
        html = receipt_renderer.html(voided, 'en')
        self.assertIn('VOID', html)
        self.assertIn('Voided on 23 Oct 2026', html)
        self.assertNotIn('disputed', html)
        self.assertIn('Ilibatilishwa tarehe 23 Okt 2026', receipt_renderer.html(voided, 'sw'))
        self.assertNotIn('VOID', receipt_renderer.html(_receipt(FULL), 'en'))

    def test_one_page_100mm_wide_however_long(self):
        long_note = {**FULL, 'note': 'August milk ' * 120}
        for snapshot in (BARE, FULL, long_note):
            layout = PdfRenderer.single_page_layout(receipt_renderer.html(_receipt(snapshot), 'en'),
                                                     receipt_renderer.PAGE_WIDTH_MM)
            self.assertEqual(len(layout.pages), 1)
            self.assertAlmostEqual(layout.pages[0].width * 25.4 / 96, 100, places=1)
        self.assertTrue(receipt_renderer.pdf(_receipt(FULL), 'sw').startswith(b'%PDF'))

    def test_file_name_is_readable_and_safe(self):
        unsafe = _receipt({**FULL, 'farm': {'name': 'Kamau / Dairy: "North"*?<>|\\'}})
        self.assertEqual(receipt_renderer.download_name(unsafe), 'Receipt RCPT-2026-000123 – Kamau Dairy North.pdf')
        self.assertEqual(receipt_renderer.download_name(_receipt({'farm': {}})), 'Receipt RCPT-2026-000123.pdf')
        self.assertEqual(safe_filename('..\x00 a\tb .pdf'), 'a b.pdf')
        self.assertEqual(len(safe_filename('x' * 400 + '.pdf')), 150)


class ReceiptPdfDownloadTestCase(BaseTestCase):

    def test_the_issued_pdf_uses_the_farm_name_and_the_new_file_name(self):
        self.tenant.name = 'Default Farm Tenant'
        headers = self.get_auth_headers(Role.FARMER)
        created = self.client.post('/api/finance/ledger', headers=headers, json={
            'transaction_type': 'Revenue', 'category': 'Milk Sale', 'amount': 500,
            'income_source': 'Gate sale', 'payment_method': 'Cash'})
        receipt = created.get_json()['receipt']
        self.assertIn('Default Farm', receipt_renderer.html(db.session.get(Receipt, receipt['id']), 'en'))
        self.assertNotIn('Tenant', receipt_renderer.html(db.session.get(Receipt, receipt['id']), 'en'))
        pdf = self.client.get(f"/api/finance/receipts/{receipt['id']}/pdf", headers=headers)
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b'%PDF'))
        disposition = unquote(pdf.headers['Content-Disposition'])
        self.assertIn(f"Receipt {receipt['receipt_number']} – Default Farm.pdf", disposition)
        self.assertEqual(db.session.get(Receipt, receipt['id']).template_version, '4')
