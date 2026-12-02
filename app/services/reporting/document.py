"""The format-neutral report: what a report says, never how a file shows it.

Builders (buyer_statement.py, farm_performance.py) return a ``ReportDocument``; exporters
(exporters/) turn one into a file, and ``to_dict`` is the JSON the frontend renders. Values are
kept typed (Decimal, int, date) with a ``Unit`` so every format can show them its own way.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional


class Unit(str, enum.Enum):
    TEXT = 'text'
    DATE = 'date'
    KES = 'kes'
    KES_PER_LITRE = 'kes_per_litre'
    LITRES = 'litres'
    COUNT = 'count'
    NUMBER = 'number'
    PERCENT = 'percent'


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    unit: Unit = Unit.TEXT


@dataclass(frozen=True)
class Table:
    key: str
    title: str
    columns: tuple[Column, ...]
    rows: tuple[dict, ...]
    totals: Optional[dict] = None  # a row in the same shape, shown last and bold
    note: Optional[str] = None


@dataclass(frozen=True)
class Figure:
    key: str
    label: str
    value: Any
    unit: Unit
    note: Optional[str] = None


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    figures: tuple[Figure, ...] = ()
    tables: tuple[Table, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FarmInfo:
    name: str
    location: Optional[str] = None


@dataclass(frozen=True)
class ReportDocument:
    kind: str
    title: str
    farm: FarmInfo
    period_start: date
    period_end: date
    generated_at: datetime  # farm-local
    sections: tuple[Section, ...]
    footer: str
    file_stem: str           # file name without the extension
    csv_table: str           # key of the table a CSV export contains
    details: tuple[tuple[str, str], ...] = ()  # extra header lines (label, text), e.g. the buyer
    language: str = 'en'
    meta: dict = field(default_factory=dict)  # ids and flags for the frontend; not printed

    def table(self, key: str) -> Table:
        for section in self.sections:
            for table in section.tables:
                if table.key == key:
                    return table
        raise KeyError(key)

    def to_dict(self) -> dict:
        return {
            'kind': self.kind,
            'title': self.title,
            'language': self.language,
            'farm': {'name': self.farm.name, 'location': self.farm.location},
            'period': {'start_date': self.period_start.isoformat(), 'end_date': self.period_end.isoformat()},
            'generated_at': self.generated_at.isoformat(),
            'details': [{'label': label, 'value': text} for label, text in self.details],
            'sections': [_section_dict(section) for section in self.sections],
            'footer': self.footer,
            **self.meta,
        }


def json_value(value):
    """A value as JSON: Decimal as a number, a date as ISO 8601."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _section_dict(section: Section) -> dict:
    return {
        'key': section.key,
        'title': section.title,
        'figures': [{
            'key': figure.key, 'label': figure.label, 'value': json_value(figure.value),
            'unit': figure.unit.value, 'note': figure.note,
        } for figure in section.figures],
        'tables': [_table_dict(table) for table in section.tables],
        'notes': list(section.notes),
    }


def _row_dict(row: Optional[dict]) -> Optional[dict]:
    return None if row is None else {key: json_value(value) for key, value in row.items()}


def _table_dict(table: Table) -> dict:
    return {
        'key': table.key,
        'title': table.title,
        'columns': [{'key': c.key, 'label': c.label, 'unit': c.unit.value} for c in table.columns],
        'rows': [_row_dict(row) for row in table.rows],
        'totals': _row_dict(table.totals),
        'note': table.note,
    }
