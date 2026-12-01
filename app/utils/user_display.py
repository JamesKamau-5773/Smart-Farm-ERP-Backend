from __future__ import annotations

from typing import Optional

from app.models.user import Role
from app.repositories.user_repo import UserRepository
from app.utils.person_name import person_name

# English role labels for `role_label` on /me. Never used as a person's name: a person without a
# real name is sent as null and the frontend words that from the role code (BR-033).
ROLE_LABELS = {
    Role.FARMER: 'Farm owner',
    Role.ADMIN: 'Admin',
    Role.SUPER_ADMIN: 'Platform admin',
    Role.FARM_ADMIN: 'Farm admin',
    Role.FARM_MANAGER: 'Farm manager',
    Role.FARM_SUPERVISOR: 'Supervisor',
    Role.FARM_HAND: 'Farm hand',
    Role.VET: 'Vet',
    Role.CUSTOMER: 'Customer',
}


def display_name(user_id: Optional[int]) -> Optional[str]:
    """The name to show for a user id, or None (no such user, or no real name)."""
    return name_for_user(UserRepository.get_by_id(user_id) if user_id else None)


def name_for_user(user) -> Optional[str]:
    """The user's real name, or None when there is none (empty, or a phone number)."""
    return person_name(user.name) if user else None


def name_for_employee(employee) -> Optional[str]:
    """The employee's real name, else their login's, else None."""
    if not employee:
        return None
    return person_name(employee.full_name) or name_for_user(getattr(employee, 'user', None))


def name_required(user) -> bool:
    """True while the account has no real name to show; PATCH /api/auth/me with `name` sets one."""
    return name_for_user(user) is None
