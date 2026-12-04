"""Every word on the customer receipt, in English and Kiswahili: the one place a label lives.

Kiswahili already reviewed in the app (frontend i18n/finance.sw.js, receipt) is reused as is. New
Kiswahili is marked ``# REVIEW`` until a native speaker checks it.
"""
from __future__ import annotations

from app.utils.language import DEFAULT_LANGUAGE, LANGUAGES

LABELS = {
    'en': {
        'title': 'Payment receipt',
        'phone': 'Tel.',
        'total_received': 'Total received',
        'received_from': 'Received from',
        'method': 'Method',
        'reference': 'Reference',
        'transaction_date': 'Transaction date',
        'description': 'Description',
        'balance_owed': 'Balance owed',
        'credit_on_account': 'Credit on account',
        'receipt_number': 'Receipt no.',
        'void': 'VOID',
        'voided_on': 'Voided on {date}',
        'footer': 'Made with Maziwa Smart',
        'clock': '12h',
        'months': ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'),
    },
    'sw': {
        'title': 'Risiti ya malipo',
        'phone': 'Simu',  # REVIEW
        'total_received': 'Jumla iliyopokelewa',
        'received_from': 'Imepokelewa kutoka',
        'method': 'Njia',
        'reference': 'Kumbukumbu',
        'transaction_date': 'Tarehe ya muamala',
        'description': 'Maelezo',
        'balance_owed': 'Salio linalodaiwa',  # REVIEW
        'credit_on_account': 'Salio la ziada kwenye akaunti',  # REVIEW
        'receipt_number': 'Nambari ya risiti',  # REVIEW (in the app, still marked REVIEW there)
        'void': 'IMEBATILISHWA',  # REVIEW
        'voided_on': 'Ilibatilishwa tarehe {date}',  # REVIEW
        'footer': 'Imetengenezwa kwa Maziwa Smart',  # REVIEW
        'clock': '24h',  # REVIEW: 17:58 rather than Swahili time (saa 11:58 jioni)
        'months': ('Jan', 'Feb', 'Mac', 'Apr', 'Mei', 'Jun', 'Jul', 'Ago', 'Sep', 'Okt', 'Nov', 'Des'),  # REVIEW
    },
}

# Payment methods as people type them (any case, with or without the hyphen) -> label per language.
# Anything else is printed as typed.
PAYMENT_METHODS = {
    'cash': {'en': 'Cash', 'sw': 'Pesa taslimu'},
    'mpesa': {'en': 'M-Pesa', 'sw': 'M-Pesa'},
    'banktransfer': {'en': 'Bank transfer', 'sw': 'Uhamisho wa benki'},
    'bank': {'en': 'Bank transfer', 'sw': 'Uhamisho wa benki'},
}


def labels(language: str) -> dict:
    return LABELS[language if language in LANGUAGES else DEFAULT_LANGUAGE]


def payment_method(value: str | None, language: str) -> str | None:
    if not value:
        return None
    key = ''.join(ch for ch in value.lower() if ch.isalnum())
    known = PAYMENT_METHODS.get(key)
    return known[language if language in LANGUAGES else DEFAULT_LANGUAGE] if known else value
