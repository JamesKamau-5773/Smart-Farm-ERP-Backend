"""Excel: one sheet per section, numbers as numbers with KES and litre formats."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.reporting.document import ReportDocument, Section, Table, Unit
from app.services.reporting.exporters import register

NUMBER_FORMATS = {
    Unit.KES: '#,##0.00',
    Unit.KES_PER_LITRE: '#,##0.00',
    Unit.LITRES: '#,##0.00',
    Unit.COUNT: '#,##0',
    Unit.NUMBER: '#,##0.0',
    Unit.PERCENT: '0.0',
    Unit.DATE: 'dd mmm yyyy',
}
UNIT_LABELS = {Unit.KES: 'KES', Unit.KES_PER_LITRE: 'KES per litre', Unit.LITRES: 'Litres', Unit.PERCENT: '%'}
BOLD = Font(bold=True)
TITLE = Font(bold=True, size=13)
MUTED = Font(color='697386', size=9)
HEADER_FILL = PatternFill('solid', fgColor='F3F5F8')
MAX_WIDTH = 60


def _cell_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    return value


def _put(sheet, row: int, column: int, value, unit: Unit, *, font=None):
    cell = sheet.cell(row=row, column=column, value=_cell_value(value))
    if unit in NUMBER_FORMATS and value is not None:
        cell.number_format = NUMBER_FORMATS[unit]
    if font is not None:
        cell.font = font
    return cell


def _sheet_title(title: str, used: set) -> str:
    base = ''.join(ch for ch in title if ch not in '[]:*?/\\')[:31] or 'Sheet'
    name, n = base, 2
    while name in used:
        suffix = f' {n}'
        name, n = base[:31 - len(suffix)] + suffix, n + 1
    used.add(name)
    return name


def _write_header(sheet, document: ReportDocument, section: Section) -> int:
    sheet.cell(row=1, column=1, value=f'{document.title} – {section.title}').font = TITLE
    sheet.cell(row=2, column=1, value=document.farm.name).font = BOLD
    row = 3
    for label, text in document.details:
        sheet.cell(row=row, column=1, value=label).font = MUTED
        sheet.cell(row=row, column=2, value=text)
        row += 1
    return row + 1


def _write_table(sheet, table: Table, row: int) -> int:
    sheet.cell(row=row, column=1, value=table.title).font = BOLD
    row += 1
    for index, column in enumerate(table.columns, start=1):
        cell = sheet.cell(row=row, column=index, value=column.label)
        cell.font, cell.fill = BOLD, HEADER_FILL
        if column.unit in NUMBER_FORMATS and column.unit != Unit.DATE:
            cell.alignment = Alignment(horizontal='right')
    row += 1
    for record in table.rows:
        for index, column in enumerate(table.columns, start=1):
            _put(sheet, row, index, record.get(column.key), column.unit)
        row += 1
    if table.totals is not None:
        for index, column in enumerate(table.columns, start=1):
            _put(sheet, row, index, table.totals.get(column.key), column.unit, font=BOLD)
        row += 1
    if table.note:
        sheet.cell(row=row, column=1, value=table.note).font = MUTED
        row += 1
    return row + 1


def _write_section(sheet, document: ReportDocument, section: Section) -> None:
    row = _write_header(sheet, document, section)
    if section.figures:
        for index, label in enumerate(('Measure', 'Value', 'Unit', 'Note'), start=1):
            cell = sheet.cell(row=row, column=index, value=label)
            cell.font, cell.fill = BOLD, HEADER_FILL
        row += 1
        for figure in section.figures:
            sheet.cell(row=row, column=1, value=figure.label)
            _put(sheet, row, 2, figure.value, figure.unit)
            sheet.cell(row=row, column=3, value=UNIT_LABELS.get(figure.unit))
            sheet.cell(row=row, column=4, value=figure.note)
            row += 1
        row += 1
    for table in section.tables:
        row = _write_table(sheet, table, row)
    for note in section.notes:
        sheet.cell(row=row, column=1, value=note).font = MUTED
        row += 1
    sheet.cell(row=row + 1, column=1, value=document.footer).font = MUTED


def _fit_columns(sheet) -> None:
    widths: dict[int, int] = {}
    for row in sheet.iter_rows(min_row=5):  # the title lines may run wide
        for cell in row:
            if cell.value is None:
                continue
            if isinstance(cell.value, (int, float)):
                length = len(f'{cell.value:,.2f}')
            elif isinstance(cell.value, (date, datetime)):
                length = 11
            else:
                length = len(str(cell.value))
            widths[cell.column] = max(widths.get(cell.column, 0), length)
    for column, width in widths.items():
        sheet.column_dimensions[get_column_letter(column)].width = min(max(width + 2, 10), MAX_WIDTH)


@register('xlsx', extension='xlsx',
          content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
def render(document: ReportDocument) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    used: set = set()
    for section in document.sections:
        sheet = workbook.create_sheet(_sheet_title(section.title, used))
        _write_section(sheet, document, section)
        _fit_columns(sheet)
    workbook.properties.title = f'{document.title} – {document.farm.name}'
    workbook.properties.creator = 'Maziwa Smart'
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
