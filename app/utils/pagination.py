"""Page parameters for list routes: ``?page=`` (from 1) and ``?per_page=`` (1-200, default 20)."""
from __future__ import annotations

from typing import Tuple

from flask import request

DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 200


def page_params(args=None) -> Tuple[int, int]:
    """(page, per_page) from the query string; unreadable values fall back to the defaults."""
    args = request.args if args is None else args
    try:
        page = max(int(args.get('page', 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(args.get('per_page', DEFAULT_PER_PAGE))
    except (TypeError, ValueError):
        per_page = DEFAULT_PER_PAGE
    return page, min(max(per_page, 1), MAX_PER_PAGE)
