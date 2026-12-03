"""Operator commands: ``flask auth audit-phones``, ``flask demo seed``, ``flask platform ...``,
``flask jobs ...``, ``flask uploads report``, ``flask errors docs``, ``flask capabilities docs``,
``flask subscription ...``.

The ``platform`` commands are the only way to reset the super admin's 2FA or move the
role. They run on the server, never over HTTP, and each prints exactly what it will
change first (all that --dry-run does), then asks for confirmation.
"""
from __future__ import annotations

import click
from flask.cli import AppGroup
from sqlalchemy import text

from app import db
from app.utils.phone_backfill import UserPhoneRecord, plan_phone_backfill

auth_cli = AppGroup('auth', help='Authentication maintenance commands.')


@auth_cli.command('audit-phones')
@click.option('--show-all', is_flag=True, help='List every planned change, not only issues.')
def audit_phones(show_all):
    """Dry run of the phone normalisation migration. Writes nothing."""
    rows = db.session.execute(text('SELECT id, phone_number, identifier, username FROM users ORDER BY id')).all()
    plan = plan_phone_backfill(UserPhoneRecord(*row) for row in rows)

    click.echo(f'Users scanned: {len(rows)}')
    for key, value in sorted(plan.summary().items()):
        click.echo(f'  {key}: {value}')
    for issue in plan.issues:
        click.echo(
            f'  [{issue.issue_type}] user={issue.user_id} source={issue.source} '
            f'raw={issue.raw_value!r} normalized={issue.normalized_value} conflicts_with={issue.conflicting_user_id}'
        )
    if show_all:
        for user_id, value in sorted(plan.changes.items()):
            click.echo(f'  [CHANGE] user={user_id} phone_number -> {value}')


demo_cli = AppGroup('demo', help='Public demo workspace ("Silato Farm").')


@demo_cli.command('seed')
@click.option('--if-missing', is_flag=True,
              help='Do nothing if the demo workspace already exists (used on every deploy).')
def seed_demo(if_missing):
    """Create or rebuild the demo workspace with data dated relative to today.

    Idempotent: replaces the demo tenant's data, never duplicates it. Runs
    whether or not DEMO_ENABLED is set, so the data can be prepared first.
    With --if-missing an existing workspace is left alone; the first visitor
    of each day refreshes its dates anyway.
    """
    from app.services.demo_account import DemoAccount
    from app.services.demo_seed_service import DemoSeedService

    if if_missing and DemoAccount.owner() is not None:
        click.echo('Demo workspace already exists; skipping seed.')
        return

    summary = DemoSeedService.seed()
    click.echo(f'Demo workspace ready (tenant {summary.tenant_id}).')
    for table, count in sorted(summary.counts.items()):
        click.echo(f'  {table}: {count}')


platform_cli = AppGroup('platform', help='Super admin recovery (server-side only).')

_REASON_HELP = 'Why this is being done (kept in the audit log). At least 10 characters.'


def _run_plan(plan, *, dry_run: bool, typed_confirmation: str | None = None) -> None:
    click.echo(plan.title)
    if plan.refused:
        raise click.ClickException(f'Refused: {plan.refusal} Nothing was changed.')
    for line in plan.changes:
        click.echo(f'  {line}')
    if dry_run:
        click.echo('Dry run: nothing was changed.')
        return
    if typed_confirmation:
        typed = click.prompt(f'Type {typed_confirmation} to confirm', default='', show_default=False)
        if typed.strip() != typed_confirmation:
            raise click.ClickException('Confirmation did not match. Nothing was changed.')
    elif not click.confirm('Apply these changes?', default=False):
        raise click.ClickException('Cancelled. Nothing was changed.')
    plan.apply()
    click.echo('Done.')


@platform_cli.command('reset-2fa')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def reset_2fa(reason, dry_run):
    """Clear the super admin's authenticator and recovery codes and end their sessions.

    They enrol two-factor authentication again at their next sign-in.
    """
    from app.services.platform_account_service import PlatformAccountService

    _run_plan(PlatformAccountService.plan_reset_2fa(reason), dry_run=dry_run)


@platform_cli.command('transfer-super-admin')
@click.option('--to', 'to_phone', required=True, help="Phone number of the account that becomes the super admin.")
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def transfer_super_admin(to_phone, reason, dry_run):
    """Demote the current super admin and make another account the super admin, atomically."""
    from app.services.platform_account_service import PlatformAccountService
    from app.utils.phone import try_to_e164

    plan = PlatformAccountService.plan_transfer(to_phone, reason)
    _run_plan(plan, dry_run=dry_run, typed_confirmation=try_to_e164(to_phone) or to_phone)


@platform_cli.command('status')
def platform_status():
    """Read-only: the super admin, where it lives, its 2FA state and what its tenant holds."""
    from app.services.platform_account_service import PlatformAccountService

    report = PlatformAccountService.status()
    click.echo(f"Platform tenant: {report['platform_tenant_id'] or 'missing (run the migrations)'}")
    if not report['super_admins']:
        click.echo('Super admin: none')
    for admin in report['super_admins']:
        click.echo(
            f"Super admin: user {admin['user_id']} ({admin['username']}), active={admin['active']}, "
            f"tenant {admin['tenant_id']}, in platform tenant={admin['in_platform_tenant']}, "
            f"2FA enrolled={admin['mfa_enrolled']}"
        )
        contents = admin['tenant_contents']
        click.echo('  Its tenant also holds: ' + (', '.join(f'{t}: {n}' for t, n in contents.items()) or 'nothing'))


@platform_cli.command('move-super-admin')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def move_super_admin(reason, dry_run):
    """Move the super admin account into the platform tenant.

    Only when its current tenant holds no farm data; otherwise use split-super-admin.
    Changes only the account (its tenant, page access, sessions) and writes an audit entry.
    """
    from app.services.platform_account_service import PlatformAccountService

    _run_plan(PlatformAccountService.plan_move(reason), dry_run=dry_run)


@platform_cli.command('split-super-admin')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--username', required=True, help='Username for the new platform admin account.')
@click.option('--name', default='', help='Display name for the new account.')
@click.option('--email', default='', help='Optional email for the new account.')
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def split_super_admin(reason, username, name, email, dry_run):
    """For a super admin whose account runs a real farm.

    The current account becomes that farm's FARMER, keeping all its data, and a new
    account (password typed at a hidden prompt) becomes the super admin in the platform tenant.
    """
    from app.services.platform_account_service import PlatformAccountService

    preview = PlatformAccountService.plan_split(reason, username=username, name=name, email=email)
    if dry_run or preview.refused:
        _run_plan(preview, dry_run=True)
        return
    password = click.prompt('Password for the new platform admin account', hide_input=True,
                            confirmation_prompt=True)
    plan = PlatformAccountService.plan_split(reason, username=username, name=name, email=email, password=password)
    _run_plan(plan, dry_run=False, typed_confirmation=username.strip())


@platform_cli.command('reset-password')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def reset_password(reason, dry_run):
    """Set a new password for the super admin (typed twice at a hidden prompt).

    Ends every session; two-factor authentication stays enrolled. Server only: never over HTTP.
    """
    from app.services.platform_account_service import PlatformAccountService

    preview = PlatformAccountService.plan_reset_password(reason)
    if dry_run or preview.refused:
        _run_plan(preview, dry_run=True)
        return
    password = click.prompt('New password for the super admin', hide_input=True, confirmation_prompt=True)
    _run_plan(PlatformAccountService.plan_reset_password(reason, password), dry_run=False)


subscription_cli = AppGroup('subscription', help="Farm subscriptions: record payments, comps and refunds (server-side only).")
_FARM_HELP = 'The farm: its tenant id, e.g. tenant_12 (or 12).'


def _farm(value):
    from app.services.subscription_admin_service import FarmNotFound, find_farm

    try:
        return find_farm(value)
    except FarmNotFound as error:
        raise click.ClickException(str(error)) from None


def _run_ledger_plan(plan, dry_run):
    _run_plan(plan, dry_run=dry_run)
    if getattr(plan, 'entry_id', None):
        click.echo(f'Ledger entry #{plan.entry_id}.')


@subscription_cli.command('status')
@click.option('--farm', 'farm', required=True, help=_FARM_HELP)
def subscription_status(farm):
    """Read-only: the farm's derived status, tier, prices and its ledger."""
    from app.services.subscription_admin_service import status_lines

    for line in status_lines(_farm(farm)):
        click.echo(line)


@subscription_cli.command('record-payment')
@click.option('--farm', 'farm', required=True, help=_FARM_HELP)
@click.option('--amount', type=click.IntRange(min=1), required=True, help='Amount received, whole KES.')
@click.option('--months', type=click.IntRange(min=1, max=36), required=True, help='Months bought (12 = one year).')
@click.option('--reference', required=True, help='The M-Pesa receipt code.')
@click.option('--paid-on', type=click.DateTime(formats=['%Y-%m-%d']), default=None,
              help='Farm day the money arrived (YYYY-MM-DD); default today.')
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def record_payment(farm, amount, months, reference, paid_on, dry_run):
    """Record a payment received outside the app. Refused below the quote; extra becomes credit."""
    from app.services.subscription_admin_service import plan_payment

    plan = plan_payment(_farm(farm), amount_kes=amount, months=months, reference=reference,
                        paid_on=paid_on.date() if paid_on else None)
    _run_ledger_plan(plan, dry_run)


@subscription_cli.command('comp')
@click.option('--farm', 'farm', required=True, help=_FARM_HELP)
@click.option('--days', type=int, required=True, help='Free days, 1 to 90 (comps stack).')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def comp(farm, days, reason, dry_run):
    """Give the farm free days."""
    from app.services.subscription_admin_service import plan_comp

    _run_ledger_plan(plan_comp(_farm(farm), days=days, reason=reason), dry_run)


@subscription_cli.command('revoke')
@click.option('--entry', 'entry_id', type=int, required=True, help='The ledger entry id (see status).')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def revoke(entry_id, reason, dry_run):
    """Cancel a comp, or a payment recorded by mistake, with a new revocation entry."""
    from app.services.subscription_admin_service import plan_revoke

    _run_ledger_plan(plan_revoke(entry_id, reason=reason), dry_run)


@subscription_cli.command('refund-note')
@click.option('--farm', 'farm', required=True, help=_FARM_HELP)
@click.option('--amount', type=click.IntRange(min=1), required=True, help='Amount returned, whole KES.')
@click.option('--reference', required=True, help='The refund transaction reference.')
@click.option('--reason', required=True, help=_REASON_HELP)
@click.option('--dry-run', is_flag=True, help='Show what would change and stop.')
def refund_note(farm, amount, reference, reason, dry_run):
    """Note money returned to the farm (lowers its credit balance; the period does not change)."""
    from app.services.subscription_admin_service import plan_refund_note

    _run_ledger_plan(plan_refund_note(_farm(farm), amount_kes=amount, reference=reference, reason=reason), dry_run)


@subscription_cli.command('backfill-trials')
@click.option('--apply', 'apply', is_flag=True, help='Write the grants. Without it, a dry run: nothing is written.')
def backfill_trials(apply):
    """Write the missing trial grant of farms created on or after the launch whose owner's phone is
    verified (counted from the day it was verified). Idempotent; prints counts only."""
    from app.services.subscription_admin_service import BackfillRefused, backfill_trials as run

    try:
        result = run(apply=apply)
    except BackfillRefused as error:
        raise click.ClickException(str(error)) from None
    click.echo(f'Farms created on or after the launch ({result.launch.isoformat()}) with no trial grant: '
               f'{result.without_grant}')
    click.echo(f"  owner's phone verified, grant {'written' if apply else 'to write'}: {result.granted}")
    click.echo(f'    of which 0 days (the phone already had a trial): {result.granted_no_trial}')
    click.echo(f'    of which counted from today (no verification record): {result.counted_from_today}')
    click.echo(f"  owner's phone not verified (stays NOT_STARTED until it is): {result.owner_not_verified}")
    click.echo('Grants written, with an audit entry each.' if apply
               else 'Dry run: nothing was written. Run again with --apply to write.')


@subscription_cli.command('reconcile')
@click.option('--dry-run', is_flag=True, help='Count what would be queried; query and change nothing.')
def reconcile(dry_run):
    """Settle stuck M-Pesa payments (run every 5 minutes): one STK query per PENDING payment at least
    2 minutes old, EXPIRED after 24 hours; lists amount mismatches to settle by hand."""
    from app.services.subscription_reconciliation import ReconcileRefused, reconcile as run, report_lines

    try:
        result = run(apply=not dry_run)
    except ReconcileRefused as error:
        raise click.ClickException(str(error)) from None
    for line in report_lines(result, apply=not dry_run):
        click.echo(line)


jobs_cli = AppGroup('jobs', help='Scheduled jobs (Render Cron Jobs run `flask jobs run <name>`).')


@jobs_cli.command('list')
def list_jobs():
    """The registered jobs and when render.yaml runs them."""
    from app.jobs import all_jobs

    for job in all_jobs():
        click.echo(f'{job.name}  [{job.schedule}]  {job.description}')


@jobs_cli.command('run')
@click.argument('name')
def run_job_command(name):
    """Run one job now. Exits non-zero if it failed, so the cron service reports the failure."""
    import json

    from app.jobs import UnknownJob
    from app.jobs.runner import run_job
    from app.models.job_run import JobRunStatus

    try:
        run = run_job(name)
    except UnknownJob as error:
        raise click.ClickException(str(error))
    click.echo(json.dumps({'job': run.name, 'status': run.status, 'summary': run.summary, 'error': run.error},
                          default=str))
    if run.status == JobRunStatus.FAILED:
        raise SystemExit(1)


uploads_cli = AppGroup('uploads', help='Stored file references (read-only reports).')


@uploads_cli.command('report')
def uploads_report():
    """Per table/column: references to local /uploads files vs Cloudinary. Changes nothing."""
    from app.services.uploads_report_service import UploadsReportService

    rows = UploadsReportService.report()
    width = max(len(row.source) for row in rows)
    click.echo(f"{'source'.ljust(width)}  local  cloudinary  other")
    for row in rows:
        click.echo(f'{row.source.ljust(width)}  {row.local:>5}  {row.cloudinary:>10}  {row.other:>5}')
    click.echo('Local references in production point at files Render has already deleted (its disk is '
               'wiped on every deploy).')


errors_cli = AppGroup('errors', help='The API error contract.')


@errors_cli.command('docs')
def write_error_docs():
    """Regenerate docs/contracts/errors.md from the error registry."""
    import pathlib

    from app.utils.error_docs import DOCS_PATH, render

    path = pathlib.Path(__file__).resolve().parent.parent / DOCS_PATH
    path.write_text(render())
    click.echo(f'Wrote {DOCS_PATH}')


capabilities_cli = AppGroup('capabilities', help='The protected actions /me reports.')


@capabilities_cli.command('docs')
def write_capability_docs():
    """Regenerate docs/contracts/capabilities.md from the policy registry."""
    from app.services.capability_docs import DOCS_PATH, render
    from app.utils.generated_docs import write

    write(DOCS_PATH, render())
    click.echo(f'Wrote {DOCS_PATH}')


def register_cli(app) -> None:
    app.cli.add_command(auth_cli)
    app.cli.add_command(demo_cli)
    app.cli.add_command(platform_cli)
    app.cli.add_command(jobs_cli)
    app.cli.add_command(uploads_cli)
    app.cli.add_command(errors_cli)
    app.cli.add_command(capabilities_cli)
    app.cli.add_command(subscription_cli)
