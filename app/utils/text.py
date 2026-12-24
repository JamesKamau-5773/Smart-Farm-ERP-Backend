"""Text people typed: optional fields, and text too long for where it is shown."""
from __future__ import annotations

from typing import Optional


def optional_text(value) -> Optional[str]:
    """The text without surrounding spaces; None when nothing was given."""
    return (str(value).strip() or None) if value is not None else None


def looks_like_email(text: str) -> bool:
    """Something before the @ and a dotted domain after it. Whether the address exists is not checked."""
    local, _, domain = text.partition('@')
    return bool(local) and '.' in domain


def shorten(text: str, limit: int) -> str:
    """The text in at most ``limit`` characters, ending in an ellipsis when some of it was left out."""
    return text if len(text) <= limit else f'{text[:limit - 1].rstrip()}…'
