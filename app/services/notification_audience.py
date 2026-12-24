"""Owner of one rule: which kinds of notification a user may see, and so who is told about each.

A notification reaches the people who can act on it: the drying reminder those who can confirm drying,
every other kind the owner, farm admins and whoever has the breeding page.
"""
from __future__ import annotations

from app.models.notification import NotificationKind
from app.models.user import Role, User
from app.services.access_policy import HERD_ANIMAL_DRY_OFF, Action, page_gate, role_allows

# Not a registered action: nobody asks for it by name, it only says who sees these kinds.
BREEDING_REMINDERS = Action(name='notifications.breeding', description='See breeding reminders and heat alerts.',
                            roles=frozenset({Role.FARMER}), page='breeding', writes=False)
AUDIENCE = {NotificationKind.DRYING_REMINDER: HERD_ANIMAL_DRY_OFF}


def may_see(user, kind: str) -> bool:
    action = AUDIENCE.get(kind, BREEDING_REMINDERS)
    return role_allows(user, action) and page_gate(user, action.page)


def visible_kinds(user) -> list[str]:
    return [kind for kind in NotificationKind.ALL if may_see(user, kind)]


def recipients(tenant_id: int, kind: str) -> list[User]:
    users = User.query.filter(User.tenant_id == tenant_id, User.is_active.is_(True)).order_by(User.id).all()
    return [user for user in users if may_see(user, kind)]
