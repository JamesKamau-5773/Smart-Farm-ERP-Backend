"""What a READ_ONLY farm may still change: the subscription write gate's one allowlist.

Applied to every request by ``app.middleware.enforce_subscription_read_only``, which runs before
idempotency handling, so a refused write never consumes its Idempotency-Key and the same queued
write succeeds when it is retried after renewal. Endpoints never check the subscription
themselves.

While the session's farm is READ_ONLY (app/services/subscription_service.py) every request with a
write method is refused with 402 ``SUBSCRIPTION_READ_ONLY``, and while it is NOT_STARTED (the
owner's phone is not verified yet) with 403 ``SUBSCRIPTION_NOT_STARTED``, for every role, staff
included, except the endpoints below. The demo and the platform are exempt. Reads (every GET, exports included) always pass. tests/
test_subscription_gate.py sends every write route in the app and fails when one is neither
refused nor listed here.
"""
from __future__ import annotations

from typing import Optional

from app.services.subscription_status import Status

READ_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})

# endpoint -> why a READ_ONLY farm may still call it. Exact names only: a new route is gated
# until it is added here on purpose.
WRITE_ALLOWED_ENDPOINTS = {
    # Sign-in and two-factor authentication.
    'auth.login': 'signing in',
    'auth.logout': 'ends this session only',
    'auth.claim_account': 'signing in to an invited account for the first time',
    'auth.switch_farm': "changes only which of the account's farms the session shows",
    'auth.register': 'creates a different workspace (with its own subscription)',
    'auth_google.google_signup': 'signing up with Google (creates a different workspace)',
    'auth_demo.start_demo_session': 'starts a session in the public demo, which is exempt',
    'auth_mfa.start_enrolment': 'two-factor authentication',
    'auth_mfa.confirm_enrolment': 'two-factor authentication',
    'auth_mfa.verify': 'two-factor authentication',
    'auth_recovery.forgot_password': 'password recovery is part of signing in',
    'auth_recovery.validate_reset_token': 'password recovery is part of signing in',
    'auth_recovery.reset_password': 'password recovery is part of signing in',
    # The user's own profile, name and password.
    'auth.update_me': "the user's own profile and name",
    'auth.change_password': "the user's own password",
    'auth.complete_password_reset': "the user's own password (a required reset)",
    'auth_verification.start_phone_verification': "verifying the user's own phone number",
    'auth_verification.send_email_verification': "verifying the user's own email address",
    'auth_verification.confirm_email_verification': "verifying the user's own email address",
    'auth_google.unlink_google': "the user's own sign-in methods",
    # The user's own read state (per user; no farm record changes).
    'notifications.mark_notification_read': "the user's own notification read state",
    'notifications.mark_all_notifications_read': "the user's own notification read state",
    # No farm session: the WhatsApp bot refuses writes itself (whatsapp_command_router).
    'whatsapp.receive_webhook': 'no session; the bot refuses farm writes itself',
    # No farm session: Safaricom's callback only settles a payment the farm started.
    'subscription.mpesa_callback': "no session; Safaricom's answer to a payment the farm started",
}

# endpoint -> why: paying is what ends READ_ONLY, so a READ_ONLY farm may pay; a NOT_STARTED farm
# may not (its trial has not started; nothing is due). Kept apart from the allowlist above.
PAY_ENDPOINTS = {
    'subscription.start_payment': 'paying is what ends READ_ONLY',
    'subscription.submit_manual_payment': 'paying outside the app, then entering the M-Pesa code, ends READ_ONLY too',
}

# The statuses in which a farm may pay: the one rule, also behind the subscription.pay capability.
PAYABLE_STATUSES = frozenset({Status.TRIAL, Status.ACTIVE, Status.GRACE, Status.READ_ONLY})


def may_pay(status: Optional[str]) -> bool:
    return status in PAYABLE_STATUSES


def is_gated(method: str, endpoint: Optional[str]) -> bool:
    """Whether the farm's subscription status matters for this request at all."""
    if (method or '').upper() in READ_METHODS or not endpoint:   # no endpoint: a 404/405 follows
        return False
    return endpoint not in WRITE_ALLOWED_ENDPOINTS


def write_refused(method: str, endpoint: Optional[str], status: Optional[str]) -> bool:
    """Whether a session whose farm is in ``status`` is refused this request."""
    if not is_gated(method, endpoint) or status is None or status in Status.WRITABLE:
        return False
    return not (endpoint in PAY_ENDPOINTS and may_pay(status))
