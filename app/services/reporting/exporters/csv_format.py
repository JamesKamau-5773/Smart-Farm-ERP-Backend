"""CSV: the report's main table (statement lines, or the month-by-month table) as plain values."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal

from app.services.reporting.document import ReportDocument
from app.services.reporting.exporters import register


def _plain(value):
    if value is None:
        return ''
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, 'f')
    return value


@register('csv', extension='csv', content_type='text/csv; charset=utf-8')
def render(document: ReportDocument) -> bytes:
    table = document.table(document.csv_table)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator='\r\n')
    writer.writerow([column.label for column in table.columns])
    for row in table.rows:
        writer.writerow([_plain(row.get(column.key)) for column in table.columns])
    if table.totals is not None:
        writer.writerow([_plain(table.totals.get(column.key)) for column in table.columns])
    # A byte-order mark so Excel opens the file as UTF-8.
    return buffer.getvalue().encode('utf-8-sig')
