from flask import g, request
from flask_jwt_extended import get_jwt_identity

from app.utils.secret_hashing import hash_secret


def tenant_based_key_func():
    """
    Limits requests based on the tenant_id in the global context.
    Falls back to IP address for unauthenticated routes like /login.
    """
    if hasattr(g, 'tenant_id') and g.tenant_id:
        try:
            user_id = get_jwt_identity()
        except RuntimeError:
            user_id = None
        if user_id:
            return f"tenant:{g.tenant_id}:user:{user_id}"
        return f"tenant:{g.tenant_id}"

    return request.remote_addr


def _json_body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _normalized_contact(value) -> str:
    from app.utils.phone import try_to_e164

    value = str(value or '').strip()
    if not value:
        return ''
    if '@' in value:
        return value.lower()
    return try_to_e164(value) or value.lower()


def _contact_key(prefix: str, raw) -> str:
    """The limiter key for a phone, email or username: a keyed hash (HMAC), never the contact.

    The key is stored by the limiter and written into its breach log line, so the contact itself
    must not be in it. Normalising first keeps every format of one contact in one bucket.
    """
    contact = _normalized_contact(raw)
    if not contact:
        return f"ip:{request.remote_addr}"
    return f"{prefix}:{hash_secret(contact, purpose='rate-limit')}"


def login_identifier_key():
    """Per-account throttle for login, independent of the caller's IP."""
    body = _json_body()
    raw = body.get('login') or body.get('email') or body.get('phone_number') or body.get('username')
    return _contact_key('login', raw)


def recovery_contact_key():
    """Per-phone/per-email throttle for recovery and verification requests."""
    body = _json_body()
    return _contact_key('contact', body.get('phone_number') or body.get('email'))


def authenticated_user_key():
    try:
        user_id = get_jwt_identity()
    except RuntimeError:
        user_id = None
    return f"user:{user_id}" if user_id else f"ip:{request.remote_addr}"
