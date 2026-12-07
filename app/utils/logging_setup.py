"""The app's one logging configuration: one JSON line per event, with the request id.

* ``configure_logging(app)`` is called once from create_app; nothing else adds handlers.
* Every request gets an id: the caller's ``X-Request-ID`` when it is a short, safe token,
  otherwise a new one. It is on every log line written during the request and echoed in the
  response header, so a farmer's support report can be matched to the server log.
* Log lines never include request bodies, passwords, tokens or secrets. Personal data is masked
  with app/utils/masking.py before it is logged.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import uuid

from flask import Flask, g, has_request_context

from app.utils.clock import utc_now
from app.utils.masking import redact_db_error_detail

REQUEST_ID_HEADER = 'X-Request-ID'
_SAFE_REQUEST_ID = re.compile(r'^[A-Za-z0-9._-]{8,64}$')
_HANDLER_MARK = '_maziwa_json_handler'
# Attributes every LogRecord has; anything else was passed with ``extra=`` and is logged as a field.
_STANDARD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {'message', 'asctime', 'request_id'}


def current_request_id():
    if has_request_context():
        return getattr(g, 'request_id', None)
    return None


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = current_request_id()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            'ts': utc_now().isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
            'level': record.levelname,
            'logger': record.name,
            'msg': record.getMessage(),
        }
        request_id = getattr(record, 'request_id', None)
        if request_id:
            entry['request_id'] = request_id
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and not key.startswith('_'):
                entry[key] = value
        if record.exc_info:
            entry['exc'] = self.formatException(record.exc_info)
        # Database error text quotes stored values (phones, emails); see app/utils/masking.py.
        for key, value in entry.items():
            if isinstance(value, str):
                entry[key] = redact_db_error_detail(value)
        return json.dumps(entry, default=str, ensure_ascii=False)


def _incoming_request_id(value) -> str:
    value = str(value or '').strip()
    return value if _SAFE_REQUEST_ID.match(value) else uuid.uuid4().hex


def configure_logging(app: Flask) -> None:
    level = str(app.config.get('LOG_LEVEL') or 'INFO').upper()
    root = logging.getLogger()
    if not any(getattr(handler, _HANDLER_MARK, False) for handler in root.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        handler.addFilter(_RequestIdFilter())
        setattr(handler, _HANDLER_MARK, True)
        root.addHandler(handler)
    root.setLevel(level)
    # Flask's own handler would print a second, unstructured copy of every app.logger line.
    app.logger.handlers.clear()
    app.logger.propagate = True
    app.logger.setLevel(level)

    @app.before_request
    def _assign_request_id():
        from flask import request

        g.request_id = _incoming_request_id(request.headers.get(REQUEST_ID_HEADER))

    @app.after_request
    def _echo_request_id(response):
        request_id = current_request_id()
        if request_id:
            response.headers[REQUEST_ID_HEADER] = request_id
        return response
