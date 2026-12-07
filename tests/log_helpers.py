"""Read captured log records exactly as production writes them (app/utils/logging_setup.py)."""
from app.utils.logging_setup import JsonFormatter


def logged_text(records) -> str:
    formatter = JsonFormatter()
    return '\n'.join(formatter.format(record) for record in records)
