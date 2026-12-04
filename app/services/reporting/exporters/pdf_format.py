"""PDF through the existing WeasyPrint renderer and one print template for every report."""
from __future__ import annotations

from app.services.pdf_renderer import PdfRenderer
from app.services.reporting.document import ReportDocument
from app.services.reporting.exporters import register
from app.services.reporting.exporters.formatting import as_text, is_numeric
from app.utils.brand_assets import logo_data_uri

TEMPLATE = 'pdf/report.html'


def view(document: ReportDocument) -> dict:
    """The document with every value already written out, for a template that only lays it out."""
    return {
        'title': document.title,
        'farm': document.farm,
        'details': document.details,
        'footer': document.footer,
        'generated': document.generated_at.strftime('%d %b %Y, %H:%M'),
        'sections': [{
            'title': section.title,
            'notes': section.notes,
            'figures': [{
                'label': figure.label, 'value': as_text(figure.value, figure.unit, with_unit=True), 'note': figure.note,
            } for figure in section.figures],
            'tables': [{
                'title': table.title,
                'note': table.note,
                'columns': [{'label': column.label, 'numeric': is_numeric(column.unit)} for column in table.columns],
                'rows': [[as_text(row.get(column.key), column.unit) for column in table.columns] for row in table.rows],
                'totals': None if table.totals is None
                else [as_text(table.totals.get(column.key), column.unit) if table.totals.get(column.key) is not None else ''
                      for column in table.columns],
            } for table in section.tables],
        } for section in document.sections],
    }


@register('pdf', extension='pdf', content_type='application/pdf')
def render(document: ReportDocument) -> bytes:
    return PdfRenderer.render(TEMPLATE, report=view(document), logo_src=logo_data_uri())
