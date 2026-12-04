"""Renders docs/contracts/capabilities.md from the policy registry (app/services/access_policy.py).

``flask capabilities docs`` writes the file; tests/test_capabilities.py fails when it is out of date.
"""
from __future__ import annotations

from app.services.access_policy import FARM_ADMIN_ROLES, ROLE_INHERITANCE, Action, actions
from app.utils.generated_docs import markdown_table

DOCS_PATH = 'docs/contracts/capabilities.md'

_HEADER = """# Capabilities

Generated from `app/services/access_policy.py` by `flask capabilities docs`. Do not edit by hand:
change the registry and run the command (a test fails while this file is out of date).

`GET /api/auth/me` returns `capabilities`: the names below that the signed-in user may perform
now. The same registry decides at the routes, so a capability listed is an action the server
accepts (record-level rules still apply: for example only an expense can be corrected). Show or
hide buttons by capability, not by role.

How an action is decided:

- **Page**: the user's page access must include it (the platform admin has no farm pages).
  "Own gate" means the action replaces the page its route's path falls under (for example heats
  due under `/api/v1/breeding/`): the roles and grant below decide, not that page.
- **Roles**: one of these roles, a role that inherits it ({inheritance}), or a farm
  administrator ({admins}); or any role the farm owner has explicitly granted the **Grant**
  page. "Exactly" means only the listed roles count (no inheritance, farm administrators or
  grants).
- **Condition**: a farm-level fact that must also hold.
- **Writes**: farm-wide read-only rules apply (the public demo, and a farm whose subscription is READ_ONLY
  or NOT_STARTED: write actions are absent from `capabilities` then).
"""


def _roles(action: Action) -> str:
    if not action.roles:
        return 'any role meeting the condition'
    roles = ', '.join(sorted(action.roles))
    return f'exactly {roles}' if not action.inherit else roles


def _page(action: Action) -> str:
    page = action.page or '—'
    return page if action.path_page_gate else f'{page} (own gate)'


def render() -> str:
    inheritance = '; '.join(f'{role} includes {", ".join(sorted(roles - {role}))}'
                            for role, roles in sorted(ROLE_INHERITANCE.items()))
    header = _HEADER.format(inheritance=inheritance, admins=', '.join(sorted(FARM_ADMIN_ROLES)))
    rows = [
        (f'`{a.name}`', a.description, _roles(a), _page(a),
         (a.grant or '—') if a.inherit else '—', a.condition_text or '—', 'yes' if a.writes else 'no')
        for a in sorted(actions(), key=lambda a: a.name)
    ]
    table = markdown_table(('Action', 'What', 'Roles', 'Page', 'Grant', 'Condition', 'Writes'), rows)
    return '\n'.join([header, *table, ''])
