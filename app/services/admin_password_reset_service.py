"""Password resets issued by a farm owner or administrator for their own users."""
from __future__ import annotations

from app import db
from app.models.user import Role, User
from app.repositories.user_repo import UserRepository
from app.services.access_policy import STAFF_PASSWORD_RESET, rank, role_allows
from app.services.audit_service import record_audit
from app.services.password_reset_link_service import PasswordResetLinkService
from app.services.session_service import SessionService
from app.services.verification_challenge_service import VerificationChallengeService
from app.utils.auth_errors import AuthError
from app.utils.user_display import name_for_user

# Ranks are part of the role model (app/services/access_policy.py): higher acts on strictly lower.


class AdminPasswordResetService:
    @staticmethod
    def authorize(actor: User, target: User, *, cross_tenant: bool = False) -> None:
        """cross_tenant: the caller is the verified platform admin (PlatformAccessService);
        everyone else may only act inside their own tenant."""
        if not role_allows(actor, STAFF_PASSWORD_RESET):
            raise AuthError('FORBIDDEN', 'Member administration access is required.', 403)
        actor_rank = rank(actor)
        if not cross_tenant and target.tenant_id != actor.tenant_id:
            # Indistinguishable from a missing user.
            raise AuthError('NOT_FOUND', 'User not found.', 404)
        if target.id == actor.id:
            raise AuthError('FORBIDDEN_TARGET', 'Use forgot password to reset your own password.', 403)
        if target.role == Role.SUPER_ADMIN or rank(target) >= actor_rank:
            raise AuthError('FORBIDDEN_TARGET', 'You cannot reset the password for this user.', 403)

    @staticmethod
    def issue(actor: User, target_user_id: int, *, ip_address=None, cross_tenant: bool = False) -> dict:
        target = UserRepository.get_by_id(target_user_id)
        if not target:
            raise AuthError('NOT_FOUND', 'User not found.', 404)
        AdminPasswordResetService.authorize(actor, target, cross_tenant=cross_tenant)
        if not target.is_active:
            raise AuthError('FORBIDDEN_TARGET', 'This account is not active. Send an account invitation instead.', 403)

        link = PasswordResetLinkService.issue(
            target, channel='admin', target=target.phone_number or target.username,
            created_by_id=actor.id, ip_address=ip_address,
        )
        SessionService.revoke_all_sessions(target)
        record_audit(
            user_id=actor.id,
            action='ADMIN_PASSWORD_RESET',
            entity_type='User',
            entity_id=target.id,
            old_value={},
            new_value={'reset_link_issued': True, 'sessions_revoked': True},
            ip_address=ip_address,
        )
        db.session.commit()

        return {
            'message': 'Reset link created. Share it with the user directly.',
            'user': {'id': target.id, 'name': name_for_user(target)},
            'reset_url': link.url,
            'expires_at': link.challenge.expires_at.isoformat(),
            'expires_in_seconds': int(VerificationChallengeService.ttl().total_seconds()),
        }
