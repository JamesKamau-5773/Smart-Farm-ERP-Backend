"""The platform admin's subscription commands (``flask subscription ...``), server-side only.

Until automatic payments exist, payments, comps, revocations and refund notes are recorded here.
Each command prints exactly what it will add first (all that --dry-run does), then asks; each
applies one ledger entry plus one audit row, in one transaction. Nothing here is logged, and the
audit row carries no personal data (ids, amounts, the reference and the operator's reason).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Callable, List, Optional

from app import db
from app.models.subscription import LedgerKind, SubscriptionLedgerEntry
from app.models.tenant import Tenant
from app.services import subscription_service as subscriptions
from app.services.audit_service import record_audit
from app.services.platform_account_service import AccountChangePlan, _check_reason, _cli_actor
from app.services.subscription_payments import (
    AUDIT_ACTIONS, PaymentRefused, add_entry, kes as _kes, prepare_payment, record_payment,
)
from app.services.subscription_status import COMP_MAX_DAYS
from app.utils.clock import farm_day_bounds, farm_today, to_farm_date, utc_now
from app.utils.jwt_payload import parse_public_id, public_tenant_id

class FarmNotFound(LookupError):
    pass


def find_farm(value: str) -> Tenant:
    """The billed tenant named by its public id (``tenant_12``) or its number (``12``)."""
    raw = parse_public_id(value, 'tenant_')
    tenant = db.session.get(Tenant, int(raw)) if raw.isdigit() else None
    if tenant is None:
        raise FarmNotFound(f'No farm {value!r}. Use the tenant id, e.g. tenant_12.')
    return tenant


def _farm_refusal(tenant: Tenant) -> Optional[str]:
    if subscriptions.is_exempt(tenant):
        return 'The demo and the platform tenant are exempt and have no subscription.'
    return None


def _period_line(tenant: Tenant) -> str:
    state = subscriptions.compute_state(tenant)
    if state is None:
        return 'status: subscriptions have not started (SUBSCRIPTION_LAUNCH_DATE unset or in the future)'
    end = state.timeline.period_last_day if state.timeline else None
    return f'status now: {state.status}, period ends {end.isoformat() if end else "never covered"}'


def _plan(title: str, tenant: Optional[Tenant], refusal: Optional[str], entry: Optional[SubscriptionLedgerEntry],
          lines: List[str], write: Optional[Callable[[], SubscriptionLedgerEntry]] = None) -> AccountChangePlan:
    """``write`` adds the entry and its audit row (default: ``entry`` as it is)."""
    plan = AccountChangePlan(title=title)
    plan.refusal = refusal
    if refusal:
        return plan
    plan.changes = [*lines, _period_line(tenant), f'audit entry {AUDIT_ACTIONS[entry.kind]}']
    write = write or (lambda: add_entry(entry, user_id=None, actor=_cli_actor()))

    def apply():
        written = write()
        db.session.commit()
        plan.entry_id = written.id

    plan.apply = apply
    return plan


def _effective_at(paid_on: Optional[date]):
    """Today's payment counts from now; an earlier farm day from that day's start."""
    if paid_on is None or paid_on == farm_today():
        return utc_now()
    return farm_day_bounds(paid_on)[0]


def plan_payment(tenant: Tenant, *, amount_kes: int, months: int, reference: str,
                 paid_on: Optional[date] = None) -> AccountChangePlan:
    title = f'Record a payment for {public_tenant_id(tenant.id)}'
    reference = (reference or '').strip().upper()
    refusal = _farm_refusal(tenant)
    if refusal is None and months < 1:
        refusal = '--months must be at least 1.'
    if refusal is None and not reference:
        refusal = '--reference is required (the M-Pesa receipt code).'
    if refusal is None and paid_on is not None and paid_on > farm_today():
        refusal = '--paid-on cannot be in the future.'
    if refusal:
        return _plan(title, tenant, refusal, None, [])

    effective_at = _effective_at(paid_on)
    try:
        prepared = prepare_payment(tenant, amount_kes=amount_kes, months=months, reference=reference,
                                   effective_at=effective_at)
    except PaymentRefused as refused:
        return _plan(title, tenant, str(refused), None, [])
    quote, extra = prepared.quote, prepared.credit_kes
    return _plan(title, tenant, None, prepared.entry, [
        f'add PAYMENT: {months} month(s), {_kes(amount_kes)}, reference {reference}, paid on '
        f'{(paid_on or farm_today()).isoformat()}',
        f'quote: {_kes(quote.amount_kes)} ({quote.tier.name}, {quote.active_cows} active cows, prices from '
        f'{quote.table.effective_from.isoformat()})',
        *([f'credit: +{_kes(extra)}'] if extra else []),
    ], write=lambda: record_payment(tenant, amount_kes=amount_kes, months=months, reference=reference,
                                    effective_at=effective_at, user_id=None, actor=_cli_actor(), quote=quote))


def plan_comp(tenant: Tenant, *, days: int, reason: str) -> AccountChangePlan:
    refusal = _farm_refusal(tenant) or _check_reason(reason)
    if refusal is None and not 1 <= days <= COMP_MAX_DAYS:
        refusal = f'--days must be between 1 and {COMP_MAX_DAYS}.'
    entry = None if refusal else SubscriptionLedgerEntry(
        tenant_id=tenant.id, kind=LedgerKind.COMP, days=days, reason=reason.strip())
    return _plan(f'Comp {public_tenant_id(tenant.id)}', tenant, refusal, entry,
                 [f'add COMP: {days} day(s), reason recorded'])


def plan_revoke(entry_id: int, *, reason: str) -> AccountChangePlan:
    target = db.session.get(SubscriptionLedgerEntry, entry_id)
    tenant = db.session.get(Tenant, target.tenant_id) if target else None
    refusal = None if target else f'No ledger entry {entry_id}.'
    if refusal is None and target.kind not in LedgerKind.REVOCABLE:
        refusal = f'Only a payment or a comp can be revoked, not a {target.kind}.'
    if refusal is None and SubscriptionLedgerEntry.query.filter_by(revokes_entry_id=entry_id).first():
        refusal = f'Entry {entry_id} is already revoked.'
    refusal = refusal or _check_reason(reason)
    entry = None if refusal else SubscriptionLedgerEntry(
        tenant_id=tenant.id, kind=LedgerKind.REVOCATION, revokes_entry_id=entry_id, reason=reason.strip())
    what = (f'{target.kind} {entry_id} of {public_tenant_id(tenant.id)} '
            f'({target.months or target.days} {"month(s)" if target.months else "day(s)"}, '
            f'{to_farm_date(target.effective_at).isoformat()})') if target and tenant else str(entry_id)
    return _plan(f'Revoke ledger entry {entry_id}', tenant, refusal, entry, [f'add REVOCATION of {what}'])


def plan_refund_note(tenant: Tenant, *, amount_kes: int, reference: str, reason: str) -> AccountChangePlan:
    reference = (reference or '').strip().upper()
    refusal = _farm_refusal(tenant) or _check_reason(reason)
    if refusal is None and amount_kes < 1:
        refusal = '--amount must be at least 1.'
    if refusal is None and not reference:
        refusal = '--reference is required.'
    entry = None if refusal else SubscriptionLedgerEntry(
        tenant_id=tenant.id, kind=LedgerKind.REFUND_NOTE, amount_kes=Decimal(amount_kes), reference=reference,
        reason=reason.strip())
    return _plan(f'Note a refund for {public_tenant_id(tenant.id)}', tenant, refusal, entry,
                 [f'add REFUND_NOTE: {_kes(amount_kes)}, reference {reference} (lowers the credit balance; '
                  'the period does not change)'])


def status_lines(tenant: Tenant) -> List[str]:
    """Read-only: the farm's derived subscription and its ledger."""
    lines = [f'Farm {public_tenant_id(tenant.id)} ({tenant.tenant_type}), created '
             f'{(to_farm_date(tenant.created_at) or "unknown")}']
    if subscriptions.is_exempt(tenant):
        return [*lines, 'Exempt (demo or platform): never billed or gated.']
    launch = subscriptions.launch_date()
    lines.append(f'Launch date: {launch.isoformat() if launch else "unset (subscriptions not started)"}')
    description = subscriptions.describe(tenant)
    if description is None:
        if launch:
            founding = subscriptions.is_founding(tenant, launch)
            lines.append(f'Not started yet. Founding farm: {"yes" if founding else "no"}')
    else:
        lines.extend(f'  {key}: {value}' for key, value in description.items())
    entries = subscriptions.ledger(tenant.id)
    revoked = subscriptions.revoked_ids(entries)
    lines.append(f'Ledger ({len(entries)} entries):' if entries else 'Ledger: no entries (derived trial)')
    for entry in entries:
        amount = f' {_kes(entry.amount_kes)}' if entry.amount_kes is not None else ''
        quoted = f' (quoted {_kes(entry.quoted_amount_kes)}, {entry.tier})' if entry.quoted_amount_kes is not None else ''
        span = f' {entry.months} month(s)' if entry.months else (f' {entry.days} day(s)' if entry.days is not None else '')
        lines.append(
            f'  #{entry.id} {to_farm_date(entry.effective_at).isoformat()} {entry.kind}{span}{amount}{quoted}'
            f'{" ref " + entry.reference if entry.reference else ""}'
            f'{" revokes #" + str(entry.revokes_entry_id) if entry.revokes_entry_id else ""}'
            f'{" [REVOKED]" if entry.id in revoked else ""}'
            f'{" - " + entry.reason if entry.reason else ""}'
        )
    return [*lines, *_mismatch_lines(tenant), *_unmatched_lines()]


def _unmatched_lines() -> List[str]:
    """M-Pesa money no payment request explains (any farm): to match to a farm by hand."""
    from app.services.subscription_reconciliation import unmatched_line, unmatched_payments

    receipts = [payment.mpesa_receipt for payment in unmatched_payments()]
    return [f'Any farm: {unmatched_line(receipts)}'] if receipts else []


def _mismatch_lines(tenant: Tenant) -> List[str]:
    """M-Pesa payments of the wrong amount (no time was added): to settle by hand."""
    from app.services.subscription_reconciliation import amount_mismatches

    mismatches = amount_mismatches(tenant.id)
    if not mismatches:
        return []
    return [f'Amount mismatches to settle by hand ({len(mismatches)}):', *(
        f'  payment #{request.id} {to_farm_date(request.created_at).isoformat()} asked {_kes(request.amount_kes)}, '
        f'paid {_kes(request.paid_amount_kes or 0)}{" ref " + request.mpesa_receipt if request.mpesa_receipt else ""}'
        for request in mismatches)]


# -- backfill-trials ----------------------------------------------------------------------------

TRIAL_BACKFILL_AUDIT_ACTION = 'SUBSCRIPTION_TRIAL_BACKFILLED'


class BackfillRefused(Exception):
    pass


@dataclass
class TrialBackfill:
    """Counts only: no farm, phone or name."""
    launch: date
    without_grant: int = 0          # farms created on or after the launch with no trial grant
    granted: int = 0                # grants written (or, in a dry run, that would be)
    granted_no_trial: int = 0       # ... of which 0 days: the phone already had a trial elsewhere
    counted_from_today: int = 0     # ... of which no verification record: counted from today
    owner_not_verified: int = 0     # skipped: the owner's phone is not verified (stays NOT_STARTED)


def backfill_trials(*, apply: bool) -> TrialBackfill:
    """Writes the trial grant of every farm created on or after the launch whose owner's phone is
    verified but which has none (for example when the launch date was set to a past day after the
    owner had verified). Uses the same function as verification, counting from the farm day the
    phone was verified. Idempotent: a farm that has a grant is never touched. Without ``apply``
    everything is rolled back."""
    from app.models.user import User
    from app.services.phone_verification_service import PhoneVerificationService

    launch = subscriptions.launch_date()
    if launch is None:
        raise BackfillRefused('SUBSCRIPTION_LAUNCH_DATE is not set: every farm counts as created before '
                              'the launch and needs no grant. Nothing was changed.')
    has_grant = db.session.query(SubscriptionLedgerEntry.id).filter(
        SubscriptionLedgerEntry.tenant_id == Tenant.id, SubscriptionLedgerEntry.kind == LedgerKind.TRIAL_GRANT,
    ).exists()
    farms = Tenant.query.filter(
        subscriptions._exempt_filter(),
        Tenant.created_at >= farm_day_bounds(launch)[0],
        ~has_grant,
    ).order_by(Tenant.id).all()

    result = TrialBackfill(launch=launch, without_grant=len(farms))
    try:
        for tenant in farms:
            owner_id = subscriptions.tenant_owner_id(tenant.id)
            owner = db.session.get(User, owner_id) if owner_id else None
            if owner is None or not owner.phone_verified or not owner.phone_number:
                result.owner_not_verified += 1
                continue
            verified_at = PhoneVerificationService.verified_at(owner)
            entry = subscriptions.grant_trial_on_phone_verified(owner, verified_at=verified_at)
            if entry is None:
                continue
            result.granted += 1
            result.granted_no_trial += entry.days == 0
            result.counted_from_today += verified_at is None
            record_audit(
                user_id=None, action=TRIAL_BACKFILL_AUDIT_ACTION, entity_type='Tenant', entity_id=tenant.id,
                old_value=None, new_value={
                    'entry_id': entry.id, 'kind': entry.kind, 'days': entry.days,
                    'counts_from': to_farm_date(entry.effective_at).isoformat(), **_cli_actor(),
                }, ip_address=None,
            )
        if apply:
            db.session.commit()
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        raise
    return result
