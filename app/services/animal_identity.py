"""An animal's name and breed from a request. Both are optional: nothing given is None, never a
placeholder such as "Unnamed" or a breed nobody chose."""
from __future__ import annotations

from typing import Optional

from app.utils.text import optional_text


def name_from(data: dict) -> Optional[str]:
    return optional_text(data.get('name'))


def breed_from(data: dict) -> Optional[str]:
    """``breed_status``; ``breed`` is its other name."""
    return optional_text(data.get('breed_status', data.get('breed')))
