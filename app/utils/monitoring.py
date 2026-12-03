"""Optional error monitoring (Sentry). Enabled only when SENTRY_DSN is set; the app works the
same without it.

Personal data is scrubbed before anything leaves the server: no request bodies, cookies,
query strings, auth headers or secret path segments (the M-Pesa callback token); the user is reduced to their numeric id; log breadcrumbs keep
only their level and logger name. ``send_default_pii`` stays off.
"""
from __future__ import annotations

from typing import Optional

from flask import Flask

_SENSITIVE_HEADERS = frozenset({'authorization', 'cookie', 'set-cookie', 'x-csrf-token', 'x-hub-signature-256'})
# Paths whose last segment is a secret.
_SECRET_PATH_PREFIXES = ('/api/subscription/mpesa/callback/',)


def _scrub_url(url):
    if isinstance(url, str):
        for prefix in _SECRET_PATH_PREFIXES:
            if prefix in url:
                return url[:url.index(prefix) + len(prefix)] + '[scrubbed]'
    return url


def scrub_event(event: dict, _hint: Optional[dict] = None) -> dict:
    request = event.get('request')
    if isinstance(request, dict):
        for key in ('data', 'cookies', 'query_string', 'env'):
            request.pop(key, None)
        if 'url' in request:
            request['url'] = _scrub_url(request['url'])
        headers = request.get('headers')
        if isinstance(headers, dict):
            request['headers'] = {
                name: ('[scrubbed]' if name.lower() in _SENSITIVE_HEADERS else value)
                for name, value in headers.items()
            }
    user = event.get('user')
    if isinstance(user, dict):
        event['user'] = {'id': user['id']} if 'id' in user else {}
    breadcrumbs = event.get('breadcrumbs')
    values = breadcrumbs.get('values') if isinstance(breadcrumbs, dict) else None
    if isinstance(values, list):
        for crumb in values:
            if isinstance(crumb, dict):
                crumb.pop('message', None)
                crumb.pop('data', None)
    return event


def init_monitoring(app: Flask) -> bool:
    """Starts Sentry when SENTRY_DSN is configured. Returns whether it did."""
    dsn = (app.config.get('SENTRY_DSN') or '').strip()
    if not dsn:
        return False
    import sentry_sdk
    from sentry_sdk.integrations.flask import FlaskIntegration

    sentry_sdk.init(
        dsn=dsn,
        integrations=[FlaskIntegration()],
        environment=app.config.get('APP_ENV'),
        send_default_pii=False,
        traces_sample_rate=0.0,
        max_request_body_size='never',
        before_send=scrub_event,
    )
    return True
