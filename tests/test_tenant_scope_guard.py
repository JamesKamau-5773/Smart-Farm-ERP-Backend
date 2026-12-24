"""Static guard: every query on a tenant-owned model in app/ is tenant-scoped, or reviewed.

A query counts as scoped when its statement mentions ``tenant`` (a ``tenant_id`` filter,
``tenant_scope(...)``, a tenant check) or goes through a shared filter builder that scopes by
tenant. A query assigned to a name is also scoped when a later statement in the same block
refines that name with a tenant filter or checks the row's tenant. Anything else must be in
ALLOWLIST with the reason it is safe; an entry that no longer matches anything fails too, so
the list stays reviewed.
"""
from __future__ import annotations

import ast
import importlib
import pkgutil
import sys
from pathlib import Path

import app.models
from app import db

APP_DIR = Path(__file__).resolve().parent.parent / 'app'
SKIPPED_DIRS = ('models',)
SCOPING_HELPERS = ('apply_ledger_filters', 'apply_production_filters')
QUERY_FUNCTIONS = ('select', 'update', 'delete')

# 'path::function' -> why the unscoped query there is safe.
ALLOWLIST: dict[str, str] = {
    # Filtered by the id of a row that was already read tenant-scoped.
    'app/api/finance.py::_serialize_transaction': "buyer of a transaction read through the tenant's ledger query",
    'app/repositories/hr_repo.py::PayrollRepository.staff_has_payroll': 'staff_id of an employee loaded tenant-scoped',
    'app/repositories/ledger_repo.py::TransactionAttachmentRepository.count_for_transaction':
        'transaction_id of a transaction loaded tenant-scoped',
    'app/services/breeding_reminder_service.py::BreedingReminderService.send':
        "cow of a breeding log whose tenant_id was checked against the job's tenant",
    'app/services/milk_row_context.py::milk_row_context': 'recorder and milker ids of milk logs read tenant-scoped',

    # Signing in and the session: the user is found before any tenant is known.
    'app/middleware.py::enforce_phone_verification': "the signed-in user, by the token's subject",
    'app/middleware.py::enforce_platform_session': "the signed-in user, by the token's subject",
    'app/middleware.py::enforce_required_password_reset': "the signed-in user, by the token's subject",
    'app/services/page_access.py::enforce_page_access': "the signed-in user, by the token's subject",
    'app/services/session_service.py::SessionService.is_token_current': "token version of the token's own user",
    'app/utils/context.py::_resolve_claims': "the token's own user; the tenant is read from it",
    'app/utils/current_user.py::live_user': "the token's own user",
    'app/repositories/user_repo.py::UserRepository.get_by_id': "sign-in and profile lookups by the token's subject",
    'app/repositories/user_repo.py::UserRepository.get_by_username': 'sign-in: usernames are unique across farms',
    'app/repositories/user_repo.py::UserRepository.get_by_username_ci': 'sign-in: usernames are unique across farms',
    'app/repositories/user_repo.py::UserRepository.get_by_email': 'sign-in and recovery: emails are unique across farms',
    'app/repositories/user_repo.py::UserRepository.get_by_email_ci': 'sign-in and recovery: emails are unique across farms',
    'app/repositories/user_repo.py::UserRepository.get_by_phone': 'sign-in and recovery: phones are unique across farms',
    'app/repositories/user_repo.py::UserRepository.find_by_legacy_phone': 'sign-in by a phone stored before E.164',

    # Invitations: found by their secret token or by the account they were issued to.
    'app/services/account_invitation_service.py::AccountInvitationService.claim_invite':
        "invite found by its token hash; the account is the invite's own",
    'app/services/account_invitation_service.py::AccountInvitationService.create_short_invite_token':
        "supersedes earlier invites of the same account",

    # Idempotency records: the cross-farm purge job.
    'app/services/idempotency_service.py::IdempotencyService.purge_created_before':
        'scheduled purge of expired records across every farm',

    # Demo account: one fixed demo owner.
    'app/services/demo_account.py::DemoAccount.owner': 'the single demo owner, by its fixed username',
    'app/services/demo_account.py::DemoAccount.is_demo_actor': "the signed-in user, by the token's subject",

    # Platform administration: cross-farm by design, platform admins only.
    'app/services/platform_access_service.py::PlatformAccessService.current_platform_admin':
        "the signed-in platform admin, by the token's subject",
    'app/services/platform_account_service.py::PlatformAccountService.super_admin': 'the platform super admin',
    'app/services/platform_account_service.py::PlatformAccountService.plan_transfer':
        'operator command: finds the new super admin by phone',
    'app/services/platform_account_service.py::PlatformAccountService.status': 'operator report of platform admins',

    # Subscriptions: M-Pesa callbacks, operator commands and the reconcile job span every farm.
    'app/services/subscription_admin_service.py::backfill_trials': "operator command: each farm's own owner",
    'app/services/subscription_admin_service.py::plan_revoke': 'operator command: entries revoking a given entry',
    'app/services/subscription_payment_claims.py::_code_claimed':
        'M-Pesa codes are unique across every farm; answers yes or no only, never whose claim it is',
    'app/services/subscription_payment_claims.py::queue':
        "the platform admin's list of claims from every farm; its route admits only the verified platform admin",
    'app/services/subscription_payment_claims.py::_locked_pending':
        'the claim a platform admin approves or rejects, by its id; its routes admit only the verified platform admin',
    'app/services/subscription_payments.py::reference_taken': 'M-Pesa receipt codes are unique across every farm',
    'app/services/subscription_reconciliation.py::reconcile': 'reconcile job over pending payments of every farm',
    'app/services/subscription_reconciliation.py::unmatched_payments': 'operator report across every farm',
    'app/services/subscription_settlement.py::_linked': 'payment request of a given ledger entry',
    'app/services/subscription_settlement.py::_locked': 'locks a payment request by its own id',
    'app/services/subscription_settlement.py::handle_callback': "M-Pesa callback, matched by Safaricom's checkout id",
}


def tenant_models() -> set[str]:
    for module in pkgutil.iter_modules(app.models.__path__):
        importlib.import_module(f'app.models.{module.name}')
    return {
        mapper.class_.__name__
        for mapper in db.Model.registry.mappers
        if 'tenant_id' in mapper.local_table.columns
    }


def _names_in(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def _queried_models(node: ast.AST, models: set[str]) -> set[str]:
    """Tenant models this node starts a query on: Model.query, db.session.query/get(...), select(...)."""
    if isinstance(node, ast.Attribute) and node.attr == 'query' and isinstance(node.value, ast.Name):
        return {node.value.id} & models
    if not isinstance(node, ast.Call):
        return set()
    func = node.func
    is_session_call = (isinstance(func, ast.Attribute) and func.attr in ('query', 'get')
                       and isinstance(func.value, ast.Attribute) and func.value.attr == 'session')
    is_core_call = isinstance(func, ast.Name) and func.id in QUERY_FUNCTIONS
    if not (is_session_call or is_core_call):
        return set()
    found = set()
    for arg in node.args:
        found |= _names_in(arg) & models
    return found


def _mentions_scope(source: str) -> bool:
    return 'tenant' in source or any(helper in source for helper in SCOPING_HELPERS)


def _assigned_name(stmt: ast.stmt) -> str | None:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        return stmt.targets[0].id
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return stmt.target.id
    return None


def _child_blocks(stmt: ast.stmt) -> list[list[ast.stmt]]:
    """Statement blocks nested in an if/for/while/with/try/match (functions and classes are visited on their own)."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return []
    blocks = [getattr(stmt, field, None) for field in ('body', 'orelse', 'finalbody')]
    blocks += [handler.body for handler in getattr(stmt, 'handlers', [])]
    blocks += [case.body for case in getattr(stmt, 'cases', [])]
    return [block for block in blocks if block]


class _Finder(ast.NodeVisitor):
    def __init__(self, source: str, models: set[str]):
        self.source = source
        self.models = models
        self.scope: list[str] = []
        self.findings: list[tuple[str, int, str]] = []

    def _visit_scope(self, node):
        self.scope.append(node.name)
        self._check_block(node.body)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _visit_scope

    def visit_Module(self, node):
        self._check_block(node.body)
        self.generic_visit(node)

    def _check_block(self, body: list[ast.stmt]):
        for index, stmt in enumerate(body):
            for inner in _child_blocks(stmt):
                self._check_block(inner)
            self._check_statement(stmt, body[index + 1:])

    def _head(self, stmt: ast.stmt) -> str:
        """The statement's own source: for an if/for/while/with/match, its header, not its body."""
        if not _child_blocks(stmt):
            return ast.get_source_segment(self.source, stmt) or ''
        header = [getattr(stmt, field, None) for field in ('test', 'target', 'iter', 'subject')]
        header += [item.context_expr for item in getattr(stmt, 'items', [])]
        return '\n'.join(ast.get_source_segment(self.source, node) or '' for node in header if node is not None)

    def _own_nodes(self, stmt: ast.stmt):
        """Nodes of this statement, not of statements nested in it (they are checked on their own)."""
        stack = [stmt]
        while stack:
            node = stack.pop()
            yield node
            for child in ast.iter_child_nodes(node):
                if not isinstance(child, ast.stmt):
                    stack.append(child)

    def _check_statement(self, stmt: ast.stmt, following: list[ast.stmt]):
        models = set()
        for node in self._own_nodes(stmt):
            models |= _queried_models(node, self.models)
        if not models:
            return
        if _mentions_scope(self._head(stmt)):
            return
        name = _assigned_name(stmt)
        if name and any(name in _names_in(later) and _mentions_scope(self._head(later)) for later in following):
            return
        function = '.'.join(self.scope) or '<module>'
        for model in sorted(models):
            self.findings.append((function, stmt.lineno, model))


def unscoped_queries() -> dict[str, list[str]]:
    """'path::function' -> ['line Model', ...] for every unscoped query on a tenant model."""
    models = tenant_models()
    found: dict[str, list[str]] = {}
    for path in sorted(APP_DIR.rglob('*.py')):
        relative = path.relative_to(APP_DIR.parent).as_posix()
        if any(f'app/{skipped}/' in relative for skipped in SKIPPED_DIRS):
            continue
        source = path.read_text()
        finder = _Finder(source, models)
        finder.visit(ast.parse(source))
        for function, line, model in finder.findings:
            found.setdefault(f'{relative}::{function}', []).append(f'{line} {model}')
    return found


def test_every_query_on_a_tenant_model_is_scoped_or_reviewed():
    unreviewed = {key: hits for key, hits in unscoped_queries().items() if key not in ALLOWLIST}
    assert not unreviewed, (
        'Queries on tenant-owned models without a tenant filter. Scope them with tenant_scope / '
        'require_tenant_id, or add a reviewed ALLOWLIST entry saying why they are safe:\n'
        + '\n'.join(f'  {key}: {", ".join(hits)}' for key, hits in sorted(unreviewed.items()))
    )


def test_allowlist_has_no_stale_entries():
    stale = sorted(set(ALLOWLIST) - set(unscoped_queries()))
    assert not stale, 'ALLOWLIST entries that no longer match an unscoped query; remove them:\n  ' + '\n  '.join(stale)


def test_allowlist_entries_give_a_reason():
    assert all(reason.strip() for reason in ALLOWLIST.values())


def test_a_new_unscoped_query_is_caught_even_beside_reviewed_ones(tmp_path, monkeypatch):
    """Exceptions are per function: a reviewed file gets no pass for its next query."""
    claims = 'services/subscription_payment_claims.py'
    target = tmp_path / 'app' / claims
    target.parent.mkdir(parents=True)
    target.write_text((APP_DIR / claims).read_text() + (
        '\n\ndef newest():\n    return SubscriptionPaymentClaim.query.first()\n'))
    monkeypatch.setattr(sys.modules[__name__], 'APP_DIR', tmp_path / 'app')
    found = set(unscoped_queries())
    assert found - set(ALLOWLIST) == {f'app/{claims}::newest'}
    assert {key for key in found if key in ALLOWLIST} == {key for key in ALLOWLIST if claims in key}
