"""The languages the app speaks, and which one a request asks for."""
from __future__ import annotations

LANGUAGES = ('en', 'sw')
DEFAULT_LANGUAGE = 'en'


def request_language(request) -> str:
    """``?lang=`` when it names a supported language, else the best match in Accept-Language, else
    English. Users have no stored language yet; the frontend sends its own app language as ``lang``."""
    requested = (request.args.get('lang') or '').strip().lower()
    if requested in LANGUAGES:
        return requested
    return request.accept_languages.best_match(LANGUAGES) or DEFAULT_LANGUAGE
