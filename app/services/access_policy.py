"""Who may do what: the one registry of protected actions and the role model behind it.

Route checks (``@requires(ACTION)`` from app/utils/decorators.py, or ``role_allows`` inside a route) and ``GET /api/auth/me``
(``capabilities``) both evaluate this registry, so the screen and the server can never disagree.

A request passes three layers, mirrored by ``allows()``:

1. the page gate (middleware ``enforce_page_access``): the user's page access includes the page of
   the route (``Action.page``). An action with ``path_page_gate=False`` replaces the page its
   route's path falls under: a narrow read inside a page (heats due inside breeding) that roles
   without that page may use;
2. the role check (``role_allows``): the role, its inherited roles, farm-admin parity, or an
   explicit grant of ``Action.grant_page`` by the farm owner; or, for ``inherit=False`` actions,
   exactly the listed roles; then ``Action.condition`` (a farm-level fact, such as the tenant type);
3. farm-wide rules for write actions (``FARM_RULES``): the read-only demo, and a farm whose
   subscription is READ_ONLY or NOT_STARTED (app/services/subscription_service.py).

Roles and page access are read live from the database, never from token claims.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, List, Optional

from app.models.user import Role
from app.services.page_access import grants, stored_page_access
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.jwt_payload import normalize_tenant_type

# -- the role model ----------------------------------------------------------------------------

# Farm-level administrators: every farm action of their own tenant. ADMIN is the cooperative
# admin. SUPER_ADMIN is deliberately absent: it never satisfies a farm role check.
FARM_ADMIN_ROLES = frozenset({Role.FARMER, Role.FARM_ADMIN, Role.ADMIN})
# A manager may do what a supervisor and a farm hand may; a supervisor what a farm hand may.
ROLE_INHERITANCE = {
    Role.FARM_MANAGER: {Role.FARM_MANAGER, Role.FARM_SUPERVISOR, Role.FARM_HAND},
    Role.FARM_SUPERVISOR: {Role.FARM_SUPERVISOR, Role.FARM_HAND},
}

# Ranks for member administration (staff password resets): a higher rank acts on a lower one.
ROLE_RANK = {
    Role.SUPER_ADMIN: 100,
    Role.ADMIN: 90,
    Role.FARM_ADMIN: 70,
    Role.FARM_MANAGER: 50,
    Role.FARM_SUPERVISOR: 40,
    Role.VET: 30,
    Role.FARM_HAND: 20,
    Role.CUSTOMER: 10,
}
SINGLE_FARM_OWNER_RANK = 80   # FARMER owning a single-farm tenant
COOPERATIVE_MEMBER_RANK = 60  # FARMER who is a member of a cooperative
MIN_MEMBER_ADMIN_RANK = 70


def normalize_role(value) -> str:
    return (value or '').strip().upper()


def effective_roles(role_value) -> set:
    role = normalize_role(role_value)
    if not role or role == Role.SUPER_ADMIN:
        return set()
    if role in FARM_ADMIN_ROLES:
        return set(FARM_ADMIN_ROLES)
    return set(ROLE_INHERITANCE.get(role, {role}))


def _tenant_type(user) -> str:
    return normalize_tenant_type(getattr(getattr(user, 'tenant', None), 'tenant_type', None))


def rank(user) -> int:
    role = normalize_role(user.role)
    if role == Role.FARMER:
        return SINGLE_FARM_OWNER_RANK if _tenant_type(user) == 'single' else COOPERATIVE_MEMBER_RANK
    return ROLE_RANK.get(role, 0)


def page_access_of(user) -> List[str]:
    return stored_page_access(user)


# -- actions -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Action:
    name: str
    description: str
    roles: FrozenSet[str] = frozenset()
    page: Optional[str] = None          # the page the route's page gate checks
    grant_page: Optional[str] = None    # an explicit grant of this page lets other roles act (default: page)
    inherit: bool = True                # False: exactly `roles` (no parity, inheritance or page grants)
    # condition(user, session_jti): session_jti is the session being described (a token just
    # issued), or None for the request's own session.
    condition: Optional[Callable[['object', Optional[str]], bool]] = field(default=None, compare=False)
    condition_text: str = ''            # the condition in words, for the generated docs
    writes: bool = True                 # farm-wide read-only rules apply to writes
    # False: the middleware does not apply the page of the route's path (page_key_for_path); this
    # action (its roles, grant and page) alone decides. Only for routes guarded by @requires.
    path_page_gate: bool = True

    @property
    def grant(self) -> Optional[str]:
        return self.grant_page or self.page


_REGISTRY: Dict[str, Action] = {}


def _action(**kwargs) -> Action:
    action = Action(**kwargs)
    if action.name in _REGISTRY:
        raise ValueError(f'Duplicate action {action.name!r}')
    _REGISTRY[action.name] = action
    return action


def _single_farm_owner_or_admin(user, session_jti=None) -> bool:
    return normalize_role(user.role) != Role.FARMER or _tenant_type(user) == 'single'


def is_farm_owner(user) -> bool:
    return normalize_role(user.role) == Role.FARMER


def has_calving_undo(user, session_jti=None) -> bool:
    return is_farm_owner(user) or bool(user.can_undo_calvings)


def _member_admin_rank(user, session_jti=None) -> bool:
    if rank(user) < MIN_MEMBER_ADMIN_RANK:
        return False
    if normalize_role(user.role) == Role.SUPER_ADMIN:
        # Only in a session that passed two-factor authentication (PlatformAccessService).
        from app.services.platform_access_service import PlatformAccessService

        if session_jti is not None:
            return PlatformAccessService.is_verified_platform_admin(user, session_jti)
        current = PlatformAccessService.current_platform_admin()
        return current is not None and current.id == user.id
    return True


def _has_farm_pages(user, session_jti=None) -> bool:
    return normalize_role(user.role) != Role.SUPER_ADMIN and bool(page_access_of(user))


def _sees_a_notification(user, session_jti=None) -> bool:
    from app.services.notification_audience import visible_kinds  # It asks this module about each kind.

    return bool(visible_kinds(user))


MILK_RELEASE = _action(
    name='milk.release', description="Lock or release a cow's milk for sale (the safety hard lock).",
    roles=frozenset({Role.FARMER, Role.FARM_ADMIN, Role.ADMIN, Role.VET}), page='medical', inherit=False)
MILK_HOLD_RECORD = _action(
    name='milk.hold.record', description="Put a cow's milk on hold.",
    roles=frozenset({Role.FARMER, Role.VET, Role.FARM_HAND}), page='safety')
MILK_TEST_RECORD = _action(
    name='milk.test.record', description='Record a milk test (a FAIL puts the milk on hold).',
    roles=frozenset({Role.FARMER, Role.VET, Role.FARM_HAND}), page='safety')
LEDGER_CORRECT = _action(
    name='ledger.correct', description='Void a ledger entry and post its replacement.',
    roles=frozenset({Role.FARMER}), page='finance')
CUSTOMERS_BALANCE_ADJUST = _action(
    name='customers.balance.adjust',
    description="Correct a buyer's balance, or enter an opening one, with a ledger entry that says why (and preview it).",
    roles=frozenset({Role.FARMER}), page='customers')
CUSTOMERS_ARCHIVE = _action(
    name='customers.archive',
    description='Archive a buyer (hidden from lists and new deliveries; history and balance kept), or restore one.',
    roles=frozenset({Role.FARMER}), page='customers')
LEDGER_RECEIPT_PHOTO_ADD = _action(
    name='ledger.receipt_photo.add', description='Attach a receipt photo to a ledger entry.',
    roles=frozenset({Role.FARMER, Role.FARM_HAND}), page='finance')
FINANCE_RECEIPT_VIEW = _action(
    name='finance.receipt.view', description='See, preview and download customer receipts.',
    roles=frozenset({Role.FARMER, Role.FARM_HAND}), page='finance', writes=False)
REPORTS_FINANCIAL = _action(
    name='reports.financial', description='View and download buyer statements and the farm performance report.',
    roles=frozenset({Role.FARMER}), page='reports', grant_page='finance', writes=False)
NOTIFICATIONS_VIEW = _action(
    name='notifications.view',
    description="See the farm's notifications (breeding reminders, heat alerts, drying reminders), mark them read and "
                'get them by email. Each person sees only the kinds they can act on.',
    inherit=False, condition=_sees_a_notification, writes=False, path_page_gate=False,
    condition_text='anyone who may see at least one kind: drying reminders for those who can confirm drying '
                   '(`herd.animal.dry_off`), the others for FARMER and whoever has the breeding page')
BREEDING_HEATS_DUE_VIEW = _action(
    name='breeding.heats_due.view',
    description='See the cows whose predicted heat window is open or opens soon (heat alerts), read-only.',
    roles=frozenset({Role.FARMER, Role.FARM_HAND, Role.VET}), grant_page='breeding', writes=False,
    path_page_gate=False)
BREEDING_HEAT_OBSERVATION_CREATE = _action(
    name='breeding.heat_observation.create',
    description='Record a heat observation for a cow still in the herd (rolls its predicted heat window forward).',
    roles=frozenset({Role.FARMER, Role.FARM_HAND, Role.VET}), grant_page='breeding', path_page_gate=False)
HERD_ANIMAL_ARCHIVE = _action(
    name='herd.animal.archive', description='Archive an animal.',
    roles=frozenset({Role.FARMER}), page='herd')
HERD_ANIMAL_DRY_OFF = _action(
    name='herd.animal.dry_off',
    description='Confirm that a cow is dried, or that she is still milked. The same people as changing her milking status.',
    roles=frozenset({Role.FARMER}), page='herd')
HERD_CALVING_UNDO = _action(
    name='herd.calving.undo', description='Undo a calving recorded by mistake (which archives its calves).',
    page='herd', inherit=False, condition=has_calving_undo,
    condition_text='the farm owner (FARMER), or a person the owner gave it to (`can_undo_calvings`)')
STAFF_CALVING_UNDO_GRANT = _action(
    name='staff.calving_undo.grant', description='Give or remove the permission to undo a calving.',
    roles=frozenset({Role.FARMER}), page='staff', inherit=False)
INVENTORY_ITEM_ARCHIVE = _action(
    name='inventory.item.archive', description='Archive an inventory item.',
    roles=frozenset({Role.FARMER}), page='inventory')
INVENTORY_ITEM_RESTORE = _action(
    name='inventory.item.restore', description='Restore an archived inventory item.',
    roles=frozenset({Role.FARMER}), page='inventory')
STAFF_ONBOARD = _action(
    name='staff.onboard', description="Invite or set up a login for a staff member's employee record.",
    roles=frozenset({Role.FARMER}), page='member_admin')
MEMBERS_INVITE = _action(
    name='members.invite', description='Invite members to this workspace, one at a time or from a CSV.',
    roles=frozenset({Role.ADMIN, Role.FARM_ADMIN, Role.FARMER}), page='member_admin', inherit=False,
    condition=_single_farm_owner_or_admin, condition_text='a FARMER only on a single-farm workspace')
UNITS_LIST = _action(
    name='units.list', description='List the farm\'s unit helpers (e.g. a bucket in kg).',
    roles=frozenset({Role.FARMER, Role.FARM_HAND, Role.VET}), page='feeding', writes=False)
UNITS_SAVE = _action(
    name='units.save', description='Save a unit helper.',
    roles=frozenset({Role.FARMER}), page='feeding', grant_page='feed')
PRODUCTION_YIELD_VERIFY = _action(
    name='production.yield.verify', description='Mark a milk record as verified.',
    roles=frozenset({Role.FARM_ADMIN, Role.FARM_MANAGER, Role.ADMIN, Role.FARMER}), page='production',
    inherit=False)
TASKS_COMPLETE = _action(
    name='tasks.complete', description='Mark a daily routine task as done (as the herdsman doing it).',
    roles=frozenset({Role.FARMER, Role.FARM_HAND}), page='tasks', inherit=False)
FARM_SETTINGS_UPDATE = _action(
    name='farm.settings.update', description="Change the farm's settings (the milking sessions it milks).",
    roles=frozenset({Role.ADMIN, Role.FARM_ADMIN, Role.FARMER}), inherit=False,
    condition=_single_farm_owner_or_admin, condition_text='a FARMER only on a single-farm workspace')
INVENTORY_ITEM_DATA_FIX = _action(
    name='inventory.item.data_fix', description="Apply the suggested fix to an inventory item's data warning.",
    roles=frozenset({Role.FARMER}), page='inventory')
INVENTORY_MOVEMENT_RECORD = _action(
    name='inventory.movement.record',
    description='Record a stock movement: stock received, issued, or a stock count adjustment.',
    roles=frozenset({Role.FARMER, Role.FARM_HAND}), page='inventory')
MEMBER_DASHBOARD_VIEW = _action(
    name='member_dashboard.view', description="Open the member dashboard (links to the member's own pages).",
    inherit=False, condition=_has_farm_pages, writes=False,
    condition_text='any farm member with at least one page (not CUSTOMER by default, never the platform admin)')
def _billed_farm_admin(user, session_jti=None) -> bool:
    """A FARMER only on a single farm, and only once subscriptions have started for a farm that is
    billed (never the demo or the platform) and whose trial has started (not NOT_STARTED)."""
    from app.services import subscription_service
    from app.services.subscription_access_policy import may_pay

    if not _single_farm_owner_or_admin(user, session_jti):
        return False
    state = subscription_service.state_for(getattr(user, 'tenant', None))
    return state is not None and may_pay(state.status)


SUBSCRIPTION_PAY = _action(
    name='subscription.pay', description="Pay for the farm's subscription.",
    roles=frozenset({Role.FARMER, Role.FARM_ADMIN, Role.ADMIN}), inherit=False, condition=_billed_farm_admin,
    # Paying is what ends READ_ONLY, so the read-only rules never remove it.
    writes=False,
    condition_text='a FARMER only on a single-farm workspace; only once subscriptions have started and the '
                   "farm's trial has started (not NOT_STARTED), never in the demo or for the platform admin")
STAFF_PASSWORD_RESET = _action(
    name='staff.password_reset', description='Issue a one-time password reset link for a lower-ranked user.',
    inherit=False, condition=_member_admin_rank,
    condition_text=f'member-administration rank {MIN_MEMBER_ADMIN_RANK} or more (FARM_ADMIN, ADMIN, a single-farm '
                   'FARMER, or the platform admin after two-factor authentication)')


def _assignment_rank(role: str) -> int:
    """How powerful a role is when given to someone: FARMER counts as a farm administrator at the
    farm owner's rank, since it is one on a single farm and has farm-admin parity in a cooperative."""
    return SINGLE_FARM_OWNER_RANK if role == Role.FARMER else ROLE_RANK.get(role, 0)


def member_roles_assignable_by(user) -> List[str]:
    """The roles this user may give a member or a staff login. Nobody may assign a role more
    powerful than their own: the farm's owner level (a single-farm FARMER, ADMIN, the platform
    admin) may assign every member role; anyone else only roles ranked below their own, so a
    FARM_ADMIN can assign neither FARM_ADMIN nor FARMER. Whether the user may invite at all is
    ``members.invite`` (or ``staff.onboard`` for staff logins)."""
    roles = Role.assignable_tenant_member_roles()
    own = rank(user)
    if own >= SINGLE_FARM_OWNER_RANK:
        return sorted(roles)
    return sorted(role for role in roles if _assignment_rank(role) < own)


def staff_roles_assignable_by(user) -> List[str]:
    """The roles this user may give a staff member's login (``staff.onboard``): the farm staff
    roles they may assign."""
    return sorted(set(member_roles_assignable_by(user)) & Role.assignable_farm_staff_roles())


def require_assignable_role(value, assignable, field_name: str = 'role') -> str:
    """The role a request assigns, upper-cased, or ApiError: MEMBER_ROLE_REQUIRED when blank,
    MEMBER_ROLE_NOT_ASSIGNABLE when it is not one of ``assignable`` (never a silent default)."""
    role = normalize_role(value if isinstance(value, str) else None)
    if not role:
        raise ApiError(ErrorCode.MEMBER_ROLE_REQUIRED, f'{field_name} is required.', 400,
                       fields={field_name: 'required'})
    allowed = sorted(assignable)
    if role not in allowed:
        raise ApiError(ErrorCode.MEMBER_ROLE_NOT_ASSIGNABLE, f'{field_name} must be one of: {", ".join(allowed)}.',
                       400, details={'assignable_roles': allowed}, fields={field_name: 'not_assignable'})
    return role


def waives_path_page_gate(view) -> bool:
    """Whether a view's action (set by ``@requires``) replaces the page of the route's path."""
    name = getattr(view, 'required_action', None)
    return name in _REGISTRY and not _REGISTRY[name].path_page_gate


def actions() -> List[Action]:
    return list(_REGISTRY.values())


def get(name: str) -> Action:
    return _REGISTRY[name]


# -- farm-wide rules ---------------------------------------------------------------------------

def _demo_is_read_only(action: Action, user) -> bool:
    if not action.writes:
        return True
    from app.services.demo_account import DemoAccount

    return not DemoAccount.is_demo_actor(user.id)


def _subscription_allows_writes(action: Action, user) -> bool:
    if not action.writes:
        return True
    from app.services import subscription_service

    return not subscription_service.refuses_writes(getattr(user, 'tenant', None))


# Each rule answers whether `user` may take `action` at farm level.
FARM_RULES: List[Callable[[Action, object], bool]] = [_demo_is_read_only, _subscription_allows_writes]


# -- evaluation --------------------------------------------------------------------------------

def page_gate(user, page: Optional[str]) -> bool:
    """The middleware page gate: farm pages do not apply to the platform admin."""
    if page is None or normalize_role(user.role) == Role.SUPER_ADMIN:
        return True
    return grants(page_access_of(user), page)


def role_allows(user, action: Action, session_jti: Optional[str] = None) -> bool:
    """The role check of a route (what role_required decided for these routes before).
    ``session_jti``: judge for that session (one just issued); None is the request's session."""
    if user is None or not user.is_active:
        return False
    if action.inherit:
        effective = effective_roles(user.role)
        allowed = bool(effective & FARM_ADMIN_ROLES or effective & action.roles)
        if not allowed and normalize_role(user.role) != Role.SUPER_ADMIN and action.grant:
            allowed = grants(page_access_of(user), action.grant)
    else:
        allowed = not action.roles or normalize_role(user.role) in action.roles
    return allowed and (action.condition is None or action.condition(user, session_jti))


def allows(user, action: Action, session_jti: Optional[str] = None) -> bool:
    """Everything the server checks for this action, at the level of the action (not a record)."""
    return (role_allows(user, action, session_jti) and page_gate(user, action.page)
            and all(rule(action, user) for rule in FARM_RULES))


def capabilities_for(user, session_jti: Optional[str] = None) -> List[str]:
    """The actions ``user`` may take in that session (None: the request's own session)."""
    return sorted(action.name for action in actions() if allows(user, action, session_jti))
