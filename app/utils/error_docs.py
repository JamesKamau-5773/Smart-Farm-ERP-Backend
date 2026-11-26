"""Renders docs/contracts/errors.md from the error registry (app/utils/api_errors.py).

``flask errors docs`` writes the file; tests/test_error_contract.py fails when it is out of date.
"""
from __future__ import annotations

from app.utils.api_errors import error_specs
from app.utils.generated_docs import markdown_table

DOCS_PATH = 'docs/contracts/errors.md'

_HEADER = """# API error codes

Generated from `app/utils/api_errors.py` by `flask errors docs`. Do not edit by hand: change the
registry and run the command (a test fails while this file is out of date).

Every error response has this shape:

```json
{ "code": "STRING_CODE", "error": "Human-readable English message", "details": { }, "fields": { } }
```

- `code` is always a string from the table below. Codes are a stable contract: the frontend
  translates by code (English and Kiswahili), so a code is never renamed or reused.
- `error` is English text for logs and English-speaking users.
- `details` is optional structured data (for example `details.reason` on `UNAUTHENTICATED`:
  `missing`, `invalid`, `expired` or `revoked`).
- `fields` is optional and the single place for per-field errors on validation failures: it maps
  each request field to a reason code (not a sentence), for example
  `{ "full_name": "required" }`. Reason codes sent today: `required`, `invalid`, `too_long`,
  `too_large`, `is_phone`; the app also words `too_short`, `too_small`, `must_be_positive`,
  `in_future`, `duplicate` and `not_found` for later use.
- Some older responses also carry other extra top-level fields (`violations`, `can_archive`,
  `demo`, `loan_balance`, `shortages`, `existing_log_id`, `message`, ...). They stay for
  compatibility; any other new field goes in `details`.
- "Status" is the usual HTTP status for the code. "redirect" means the code arrives as
  `?error_code=` on a redirect, not in a JSON body. Reserved codes are documented for later phases
  and are not returned yet.
"""


def render() -> str:
    lines = [_HEADER]
    groups = []
    for spec in error_specs():
        if spec.group not in groups:
            groups.append(spec.group)
    for group in groups:
        rows = []
        for spec in (s for s in error_specs() if s.group == group):
            status = str(spec.status) if spec.status else 'redirect' if spec.group == 'Account' else '—'
            when = f'**Reserved, not returned yet.** {spec.description}' if spec.reserved else spec.description
            rows.append((f'`{spec.code}`', status, when))
        lines += [f'## {group}', '', *markdown_table(('Code', 'Status', 'When'), rows), '']
    return '\n'.join(lines)
