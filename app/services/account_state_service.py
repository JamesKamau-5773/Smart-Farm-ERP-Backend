"""Derives the frontend-facing ``auth_state`` and ``account_flags`` for a user."""
from __future__ import annotations

from typing import Optional

from app.models.user import User
from app.repositories.social_account_repo import SocialAccountRepository
from app.services.session_service import AuthMethod
from app.utils.user_display import name_required


class AuthState:
    ACTIVE = 'ACTIVE'
    PASSWORD_RESET_REQUIRED = 'PASSWORD_RESET_REQUIRED'
    PHONE_VERIFICATION_REQUIRED = 'PHONE_VERIFICATION_REQUIRED'


class AccountStateService:
    @staticmethod
    def requires_phone_verification(user: User, auth_method: str) -> bool:
        # Only social sign-ins are gated; password users get the needs_phone nudge. The demo never.
        from app.services.demo_account import DemoAccount

        return auth_method == AuthMethod.GOOGLE and not user.phone_verified and not DemoAccount.is_demo_user(user)

    @staticmethod
    def auth_state(user: User, auth_method: str) -> str:
        if user.requires_password_reset:
            return AuthState.PASSWORD_RESET_REQUIRED
        if AccountStateService.requires_phone_verification(user, auth_method):
            return AuthState.PHONE_VERIFICATION_REQUIRED
        return AuthState.ACTIVE

    @staticmethod
    def account_flags(user: User) -> dict:
        from app.services.demo_account import DemoAccount

        # The demo account has no phone and is never asked for one: needs_phone false and
        # phone_verified null ("does not apply"), so no add- or verify-phone prompt shows.
        is_demo = DemoAccount.is_demo_user(user)
        return {
            'needs_phone': False if is_demo else user.needs_phone,
            'phone_verified': None if is_demo else bool(user.phone_verified),
            'email_verified': bool(user.email_verified),
            'has_password': bool(user.has_password),
            'linked_providers': SocialAccountRepository.providers_for_user(user.id) if user.id else [],
            # No real name on record (empty, or a phone number): the app asks for one, set with
            # PATCH /api/auth/me {"name": ...}. Until then the account's name is sent as null.
            'name_required': name_required(user),
        }

    @staticmethod
    def describe(user: User, auth_method: str, jti: Optional[str] = None) -> dict:
        from app.services.demo_account import DemoAccount
        from app.services.mfa_service import MfaService
        from app.services.platform_account_service import PlatformAccountService

        return {
            'auth_state': AccountStateService.auth_state(user, auth_method),
            'account_flags': AccountStateService.account_flags(user),
            # is_demo / read_only: the frontend renders the demo banner and hides
            # write controls from these; the server enforces read-only regardless.
            **DemoAccount.describe(user),
            # Platform admin routing: false/false/false for every farm user.
            'is_platform_admin': PlatformAccountService.is_platform_super_admin(user),
            **MfaService.describe(user, jti),
        }
