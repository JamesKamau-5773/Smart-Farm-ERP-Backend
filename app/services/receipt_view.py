"""The data the customer receipt shows, built from a receipt's frozen snapshot in one language.

The template (templates/pdf/receipt.html) renders only what this returns, for the PDF and the
in-app preview alike. Words come from receipt_labels; which rows appear is decided here, once:
a row is shown only when it has a value.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.models.finance import Receipt, ReceiptStatus
from app.services.receipt_labels import labels, payment_method
from app.utils.clock import farm_timezone
from app.utils.phone import to_display

# Descriptions the app writes itself when the farmer typed none. Receipts issued before the
# snapshot kept the typed note separately carry only the description; these are not printed.
_GENERATED_DESCRIPTION = re.compile(r'^(Payment from |Correction of ledger transaction #)')


def farm_time(value) -> datetime | None:
    """A stored timestamp (datetime or ISO text; naive means UTC) in the farm's time zone."""
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(farm_timezone())


def _date(value: datetime, words: dict) -> str:
    return f"{value.day} {words['months'][value.month - 1]} {value.year}"


def _date_time(value: datetime, words: dict) -> str:
    if words['clock'] == '24h':
        time = value.strftime('%H:%M')
    else:
        time = f"{value.hour % 12 or 12}:{value:%M} {'AM' if value.hour < 12 else 'PM'}"
    return f'{_date(value, words)}, {time}'


def _money(currency: str, amount) -> str:
    return f'{currency} {float(amount):,.2f}'


def _note(snapshot: dict) -> str | None:
    if 'note' in snapshot:
        return snapshot['note']
    description = snapshot.get('description')
    return None if not description or _GENERATED_DESCRIPTION.match(description) else description


def _balance_row(snapshot: dict, currency: str) -> tuple[str, str | None]:
    balance = snapshot.get('balance_after')
    if balance is None:
        return 'balance_owed', None
    if balance < 0:
        return 'credit_on_account', _money(currency, -balance)
    return 'balance_owed', _money(currency, balance)


def _visible(rows, words: dict) -> list[dict]:
    """The one visibility rule: a row with no value is left out, never printed as a placeholder."""
    return [{'label': words[key], 'value': value} for key, value in rows if value not in (None, '')]


def build(receipt: Receipt, language: str) -> dict:
    words = labels(language)
    snapshot = receipt.snapshot or {}
    farm = snapshot.get('farm') or {}
    currency = receipt.currency or snapshot.get('currency') or 'KES'
    paid_at = farm_time(snapshot.get('transaction_date'))
    voided_at = farm_time(receipt.voided_at) if receipt.status == ReceiptStatus.VOIDED.value else None
    rows = _visible([
        ('received_from', snapshot.get('counterparty_name')),
        ('method', payment_method(snapshot.get('payment_method'), language)),
        ('reference', snapshot.get('payment_reference')),
        ('transaction_date', _date_time(paid_at, words) if paid_at else None),
        ('description', _note(snapshot)),
        _balance_row(snapshot, currency),
        ('receipt_number', receipt.receipt_number),
    ], words)
    return {
        'language': language,
        'title': words['title'],
        'farm_name': farm.get('name'),
        'phone': _visible([('phone', to_display(farm.get('receipt_phone')))], words),
        'total_label': words['total_received'],
        'total': _money(currency, snapshot.get('amount', 0)),
        'void': {
            'label': words['void'],
            'date_line': words['voided_on'].format(date=_date(voided_at, words)),
        } if voided_at else None,
        'rows': rows,
        'footer': words['footer'],
    }
