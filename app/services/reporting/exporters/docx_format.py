"""Word: the PDF's layout as headings, figure tables and data tables."""
from __future__ import annotations

from io import BytesIO

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt, RGBColor

from app.services.reporting.document import ReportDocument, Table
from app.services.reporting.exporters import register
from app.services.reporting.exporters.formatting import as_text, is_numeric

ACCENT = RGBColor(0x08, 0x7C, 0xB9)
INK = RGBColor(0x17, 0x20, 0x33)
MUTED = RGBColor(0x69, 0x73, 0x86)
WIDE_TABLE_COLUMNS = 7


def _style(document) -> None:
    normal = document.styles['Normal']
    normal.font.name = 'Calibri'
    normal.font.size = Pt(9.5)
    normal.font.color.rgb = INK
    for name, size in (('Title', 18), ('Heading 1', 12), ('Heading 2', 10)):
        style = document.styles[name]
        style.font.name = 'Calibri'
        style.font.size = Pt(size)
        style.font.color.rgb = ACCENT if name != 'Title' else INK


def _page(document, landscape: bool) -> None:
    section = document.sections[0]
    section.page_width, section.page_height = (Mm(297), Mm(210)) if landscape else (Mm(210), Mm(297))
    section.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
    for side in ('left_margin', 'right_margin', 'top_margin', 'bottom_margin'):
        setattr(section, side, Mm(15))


def _muted(paragraph, text: str, size: float = 8):
    run = paragraph.add_run(text)
    run.font.size, run.font.color.rgb = Pt(size), MUTED
    return run


def _cell_text(cell, text: str, *, bold: bool = False, right: bool = False) -> None:
    paragraph = cell.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if right else WD_ALIGN_PARAGRAPH.LEFT
    run = paragraph.add_run(text)
    run.bold = bold
    run.font.size = Pt(8.5)


def _data_table(document, table: Table) -> None:
    grid = document.add_table(rows=1, cols=len(table.columns))
    grid.style = 'Table Grid'
    grid.alignment = WD_TABLE_ALIGNMENT.CENTER
    for cell, column in zip(grid.rows[0].cells, table.columns):
        _cell_text(cell, column.label, bold=True, right=is_numeric(column.unit))
    for record in table.rows:
        cells = grid.add_row().cells
        for cell, column in zip(cells, table.columns):
            _cell_text(cell, as_text(record.get(column.key), column.unit), right=is_numeric(column.unit))
    if table.totals is not None:
        cells = grid.add_row().cells
        for cell, column in zip(cells, table.columns):
            value = table.totals.get(column.key)
            _cell_text(cell, '' if value is None else as_text(value, column.unit), bold=True,
                       right=is_numeric(column.unit))
    if table.note:
        _muted(document.add_paragraph(), table.note)


@register('docx', extension='docx',
          content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
def render(report: ReportDocument) -> bytes:
    document = Document()
    _style(document)
    widest = max((len(t.columns) for s in report.sections for t in s.tables), default=0)
    _page(document, landscape=widest >= WIDE_TABLE_COLUMNS)

    document.add_paragraph(report.title, style='Title')
    farm = document.add_paragraph()
    farm.add_run(report.farm.name).bold = True
    if report.farm.location:
        _muted(farm, f'  {report.farm.location}', 9)
    if report.details:
        details = document.add_table(rows=0, cols=2)
        for label, text in report.details:
            cells = details.add_row().cells
            _muted(cells[0].paragraphs[0], label, 8.5)
            _cell_text(cells[1], text, bold=True)

    for section in report.sections:
        document.add_heading(section.title, level=1)
        if section.figures:
            figures = document.add_table(rows=0, cols=2)
            figures.style = 'Table Grid'
            for figure in section.figures:
                cells = figures.add_row().cells
                _cell_text(cells[0], figure.label)
                _cell_text(cells[1], as_text(figure.value, figure.unit, with_unit=True), bold=True, right=True)
                if figure.note:
                    _muted(cells[0].add_paragraph(), figure.note, 7.5)
        for table in section.tables:
            if len(section.tables) > 1 or table.title != section.title:
                document.add_heading(table.title, level=2)
            _data_table(document, table)
        for note in section.notes:
            _muted(document.add_paragraph(), note)

    footer = document.sections[0].footer.paragraphs[0]
    _muted(footer, f'{report.footer} Generated {report.generated_at.strftime("%d %b %Y, %H:%M")}.', 7.5)
    document.core_properties.title = f'{report.title} – {report.farm.name}'
    document.core_properties.author = 'Maziwa Smart'

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()
