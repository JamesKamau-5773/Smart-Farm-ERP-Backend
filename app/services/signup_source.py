"""Where a self-service sign-up came from: the first public visit's campaign tags, the site that
linked to it and the page it landed on, as the web app sends them with registration
(``signup_source``). Read once and kept on the tenant, for counting sign-ups by channel.

Optional and lenient by design: a missing, malformed or oversized value never fails a
registration. Unknown keys and non-text values are dropped, text is trimmed and cut to
MAX_LENGTH, and a source with nothing left is no source.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Optional

MAX_LENGTH = 200


@dataclass(frozen=True)
class SignupSource:
    utm_source: Optional[str] = None
    utm_medium: Optional[str] = None
    utm_campaign: Optional[str] = None
    referrer_host: Optional[str] = None
    landing_path: Optional[str] = None

    @classmethod
    def from_payload(cls, value: Any) -> Optional['SignupSource']:
        if not isinstance(value, dict):
            return None
        cleaned = {field.name: _clip(value.get(field.name)) for field in fields(cls)}
        if not any(cleaned.values()):
            return None
        return cls(**cleaned)

    def apply_to(self, tenant) -> None:
        """Writes the source onto the tenant's signup_* columns."""
        for field in fields(self):
            setattr(tenant, f'signup_{field.name}', getattr(self, field.name))


def _clip(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()[:MAX_LENGTH]
    return text or None
