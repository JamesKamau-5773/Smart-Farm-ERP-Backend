"""The farm facts every session payload carries (the farm's day and milking sessions):
GET /api/auth/me, login, demo and farm switch.

Read when the response is made, never stored in the token. ``farm_today`` is the farm's calendar
day (app/utils/clock.py, Africa/Nairobi) at that moment: a client must not keep it across the
farm's midnight; it re-reads /me, or takes ``meta.farm_today`` from the milk lists.
"""
from __future__ import annotations

from app.utils.clock import farm_timezone_name, farm_today


def farm_context(farm=None) -> dict:
    return {
        'farm_timezone': farm_timezone_name(),
        'farm_today': farm_today().isoformat(),
        # The sessions the farm milks (PATCH /api/farm/settings); null without an active farm.
        'milking_sessions': farm.sessions if farm is not None else None,
    }
