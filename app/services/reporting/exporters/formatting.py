"""Values as text, for the formats that print them (PDF, DOCX). Spreadsheets keep numbers."""
from __future__ import annotations

from datetime import date, datetime

from app.services.reporting.document import Unit

EMPTY = '—'
_NUMERIC = {Unit.KES, Unit.KES_PER_LITRE, Unit.LITRES, Unit.COUNT, Unit.NUMBER, Unit.PERCENT}


def is_numeric(unit: Unit) -> bool:
    return unit in _NUMERIC


def as_text(value, unit: Unit, *, with_unit: bool = False) -> str:
    """``with_unit`` adds the unit (``KES 1,200.00``) where no column header carries it."""
    if value is None or value == '':
        return EMPTY
    if unit == Unit.DATE and isinstance(value, (date, datetime)):
        return value.strftime('%d %b %Y')
    if unit == Unit.KES:
        text = f'{value:,.2f}'
        return f'KES {text}' if with_unit else text
    if unit == Unit.KES_PER_LITRE:
        text = f'{value:,.2f}'
        return f'KES {text} per litre' if with_unit else text
    if unit == Unit.LITRES:
        text = f'{value:,.2f}'
        return f'{text} L' if with_unit else text
    if unit == Unit.COUNT:
        return f'{int(value):,}'
    if unit == Unit.NUMBER:
        return f'{value:,}'
    if unit == Unit.PERCENT:
        return f'{value:,.1f}%'
    return str(value)
