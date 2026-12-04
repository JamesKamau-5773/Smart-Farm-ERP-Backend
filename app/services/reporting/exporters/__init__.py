"""The export formats, one exporter each, looked up by name.

An exporter turns a ReportDocument into a file and knows nothing about any one report. A new
format is a new module with a registered exporter, imported at the bottom of this file; no
report builder or route changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Tuple

from app.services.reporting.document import ReportDocument
from app.utils.api_errors import ApiError, ErrorCode

JSON_FORMAT = 'json'


@dataclass(frozen=True)
class ExportedFile:
    content: bytes
    filename: str
    content_type: str


@dataclass(frozen=True)
class Exporter:
    name: str
    extension: str
    content_type: str
    render: Callable[[ReportDocument], bytes]

    def export(self, document: ReportDocument) -> ExportedFile:
        return ExportedFile(self.render(document), f'{document.file_stem}.{self.extension}', self.content_type)


_EXPORTERS: Dict[str, Exporter] = {}


def register(name: str, *, extension: str, content_type: str):
    def decorator(render: Callable[[ReportDocument], bytes]):
        if name in _EXPORTERS or name == JSON_FORMAT:
            raise ValueError(f'Duplicate export format {name!r}')
        _EXPORTERS[name] = Exporter(name, extension, content_type, render)
        return render
    return decorator


def formats() -> Tuple[str, ...]:
    """Every format a report can be asked for, JSON first."""
    return (JSON_FORMAT, *_EXPORTERS)


def requested_format(value) -> str:
    """The ``format`` query argument: JSON when absent; an unknown one is a 400."""
    name = (value or JSON_FORMAT).strip().lower()
    if name != JSON_FORMAT and name not in _EXPORTERS:
        allowed = ', '.join(formats())
        raise ApiError(ErrorCode.VALIDATION_ERROR, f'Unknown format {name!r}. Use one of: {allowed}.',
                       fields={'format': 'invalid'}, allowed_formats=list(formats()))
    return name


def exporter_for(name: str) -> Exporter:
    return _EXPORTERS[name]


# Registered formats (each module registers itself on import).
from app.services.reporting.exporters import pdf_format, xlsx_format, docx_format, csv_format  # noqa: E402,F401
