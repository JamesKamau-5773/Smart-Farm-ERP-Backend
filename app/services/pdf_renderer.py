"""Renders an HTML template to PDF bytes."""
from __future__ import annotations

import math

from flask import render_template
from weasyprint import CSS, HTML

_PX_PER_MM = 96 / 25.4
# Taller than any receipt; the first pass measures the content at this height.
_MEASURE_HEIGHT_MM = 2000


class PdfRenderer:
    @staticmethod
    def html(template: str, **context) -> str:
        return render_template(template, **context)

    @staticmethod
    def render(template: str, **context) -> bytes:
        return HTML(string=PdfRenderer.html(template, **context)).write_pdf()

    @staticmethod
    def single_page_layout(html: str, width_mm: float):
        """One page ``width_mm`` wide and exactly as tall as the content (a till-roll receipt): the
        document is laid out once on a very tall page to measure it, then again at that height.
        The HTML itself is unchanged, so a browser shows the same page. Returns WeasyPrint's laid-out
        document (``.pages``, ``.write_pdf()``)."""
        def page(height_mm: float) -> CSS:
            # !important: the size wins over the template's own @page rule.
            return CSS(string=f'@page {{ size: {width_mm}mm {height_mm}mm !important; margin: 0 !important; }}')

        document = HTML(string=html)
        measured = document.render(stylesheets=[page(_MEASURE_HEIGHT_MM)])
        root = measured.pages[0]._page_box.children[0]
        height_mm = math.ceil(root.margin_height() / _PX_PER_MM) + 1
        return document.render(stylesheets=[page(min(height_mm, _MEASURE_HEIGHT_MM))])

    @staticmethod
    def single_page(html: str, width_mm: float) -> bytes:
        return PdfRenderer.single_page_layout(html, width_mm).write_pdf()
