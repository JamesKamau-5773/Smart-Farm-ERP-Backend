"""Turns a receipt into the customer copy: the HTML page (the in-app preview) and the PDF printed
from that same HTML. One template, one view; nothing else draws a receipt."""
from __future__ import annotations

from app.models.finance import Receipt
from app.services import receipt_view
from app.services.pdf_renderer import PdfRenderer
from app.utils.filenames import safe_filename

TEMPLATE = 'pdf/receipt.html'
# 4: the customer copy: farm name on top, only the fields that have a value, English or
# Kiswahili, 100 mm wide on one page, the same page as the in-app preview.
TEMPLATE_VERSION = '4'
# The language of the original, stored when a receipt is issued; other copies are made when asked for.
ISSUE_LANGUAGE = 'en'
# Sized for phones: about the width of a till roll, one page as tall as the receipt.
PAGE_WIDTH_MM = 100


def html(receipt: Receipt, language: str) -> str:
    return PdfRenderer.html(TEMPLATE, receipt=receipt_view.build(receipt, language))


def pdf(receipt: Receipt, language: str) -> bytes:
    return PdfRenderer.single_page(html(receipt, language), PAGE_WIDTH_MM)


def download_name(receipt: Receipt) -> str:
    farm_name = ((receipt.snapshot or {}).get('farm') or {}).get('name') or ''
    name = f'Receipt {receipt.receipt_number} – {farm_name}' if farm_name else f'Receipt {receipt.receipt_number}'
    return safe_filename(f'{name}.pdf')
