"""Buyer performance for one buyer or several at once (BR-012): deliveries, revenue and payments
by day, and what is outstanding, combined on the server.

An id is a customer (the Buyers page) or, when no customer has it, a legacy ``Buyer``.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy import func

from app import db
from app.models.finance import Buyer, Customer, Delivery, SalesLedger, Transaction, TransactionStatus, TransactionType
from app.services.buyer_service import BuyerService
from app.services.customer_balances import owed
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import local_date_sql

MAX_BUYERS = 100


def parse_buyer_ids(values: list) -> list[int]:
    """``buyer_id=1,2,3`` or a repeated ``buyer_id``: the ids, once each, in the order sent."""
    raw = [part.strip() for value in values for part in str(value).split(',') if part.strip()]
    if not raw:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'buyer_id is required.', fields={'buyer_id': 'required'})
    try:
        ids = list(dict.fromkeys(int(part) for part in raw))
    except ValueError:
        raise ApiError(ErrorCode.VALIDATION_ERROR, 'buyer_id must be whole numbers, separated by commas.',
                       fields={'buyer_id': 'invalid'}) from None
    if len(ids) > MAX_BUYERS:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f'buyer_id lists at most {MAX_BUYERS} buyers.',
                       fields={'buyer_id': 'too_large'})
    return ids


def performance(tenant_id: int, buyer_ids: list[int], start: Optional[date], end: Optional[date]) -> dict:
    buyers = [_one(tenant_id, buyer_id, start, end) for buyer_id in buyer_ids]
    missing = [buyer_id for buyer_id, found in zip(buyer_ids, buyers) if found is None]
    if missing:
        raise ApiError(ErrorCode.NOT_FOUND, 'Customer/Buyer not found.', details={'missing_ids': missing})

    by_date: dict[str, dict] = {}
    for buyer in buyers:
        for record in buyer['daily_records']:
            day = by_date.setdefault(record['date'], {'date': record['date'], 'milk_delivered_liters': 0.0,
                                                      'revenue_kes': 0.0, 'amount_paid_kes': 0.0})
            for figure in ('milk_delivered_liters', 'revenue_kes', 'amount_paid_kes'):
                day[figure] += record[figure]
    daily_records = sorted(by_date.values(), key=lambda record: record['date'], reverse=True)

    single = len(buyers) == 1
    return {
        'buyer': {'id': buyers[0]['id'], 'name': buyers[0]['name']} if single else None,
        'buyers': [{'id': b['id'], 'name': b['name'], 'outstanding_balance_kes': b['outstanding']} for b in buyers],
        'summary': {
            'milk_delivered_liters': sum(r['milk_delivered_liters'] for r in daily_records),
            'revenue_kes': sum(r['revenue_kes'] for r in daily_records),
            'amount_paid_kes': sum(r['amount_paid_kes'] for r in daily_records),
            # One buyer: its own balance (a credit is negative). Several: what they owe, credits not
            # subtracted from what the others owe (the rule of the customer list summary, BR-002).
            'outstanding_balance_kes': buyers[0]['outstanding'] if single
            else float(sum(owed(b['outstanding']) for b in buyers)),
        },
        'daily_records': daily_records,
    }


def _one(tenant_id: int, buyer_id: int, start, end) -> Optional[dict]:
    customer = db.session.query(Customer).filter_by(id=buyer_id, tenant_id=tenant_id).first()
    if customer:
        name, outstanding = customer.name, float(customer.account_balance or 0.0)
        sales = db.session.query(
            Delivery.date.label('date'), func.sum(Delivery.liters_delivered).label('liters'),
            func.sum(Delivery.total_price).label('revenue'),
        ).filter(
            Delivery.tenant_id == tenant_id, Delivery.customer_id == buyer_id, *_within(Delivery.date, start, end),
        ).group_by(Delivery.date).all()
        payments = _payments(tenant_id, Transaction.customer_id == buyer_id, start, end)
    else:
        buyer = db.session.query(Buyer).filter_by(id=buyer_id, tenant_id=tenant_id).first()
        if not buyer:
            return None
        # What the ledger says is still owed (sales less payments applied to them).
        name, outstanding = buyer.name, BuyerService.get_buyer_balance(buyer_id, tenant_id)
        sales = db.session.query(
            SalesLedger.date.label('date'), func.sum(SalesLedger.liters_sold).label('liters'),
            func.sum(SalesLedger.total_cost).label('revenue'),
        ).filter(
            SalesLedger.tenant_id == tenant_id, SalesLedger.buyer_id == buyer_id, *_within(SalesLedger.date, start, end),
        ).group_by(SalesLedger.date).all()
        payments = _payments(tenant_id, Transaction.buyer_id == buyer_id, start, end)

    records: dict[str, dict] = {}
    for row in sales:
        key = _day(row.date)
        records[key] = {'date': key, 'milk_delivered_liters': float(row.liters or 0.0),
                        'revenue_kes': float(row.revenue or 0.0), 'amount_paid_kes': 0.0}
    for row in payments:
        key = _day(row.date)
        records.setdefault(key, {'date': key, 'milk_delivered_liters': 0.0, 'revenue_kes': 0.0, 'amount_paid_kes': 0.0})
        records[key]['amount_paid_kes'] = float(row.paid or 0.0)
    return {'id': buyer_id, 'name': name, 'outstanding': outstanding, 'daily_records': list(records.values())}


def _payments(tenant_id: int, owner_filter, start, end):
    day = local_date_sql(Transaction.timestamp)
    return db.session.query(day.label('date'), func.sum(Transaction.amount).label('paid')).filter(
        Transaction.tenant_id == tenant_id, owner_filter,
        Transaction.transaction_type == TransactionType.PAYMENT,
        Transaction.status == TransactionStatus.POSTED.value, *_within(day, start, end),
    ).group_by(day).all()


def _within(column, start, end) -> list:
    """Date bounds that were given (a missing one leaves that side open; before, it was a 500)."""
    conditions = []
    if start is not None:
        conditions.append(column >= start)
    if end is not None:
        conditions.append(column <= end)
    return conditions


def _day(value) -> str:
    return value.isoformat() if hasattr(value, 'isoformat') else str(value)
