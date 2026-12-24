"""A buyer's statement for a date range: opening balance, every sale, payment and balance adjustment in date order
with a running balance, the period's totals and the closing balance.

The id is a customer (the Buyers page) or, when no customer has it, a legacy ``Buyer``; the same
rule as buyer performance (BR-012). The balance stored today is the anchor: the closing balance
is today's balance less what was charged or adjusted after the end date plus what was paid after it, and the
opening balance follows from the closing one. The statement therefore always ends on the balance
the Buyers page shows, opening balances entered at sign-up included.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func

from app import db
from app.models.finance import AdjustmentReason, Buyer, Customer, Delivery, SalesLedger, Transaction, TransactionStatus, TransactionType
from app.repositories.user_repo import UserRepository
from app.services.balance_adjustment_view import describe, signed_amount_sql
from app.services.buyer_service import BuyerService
from app.services.reporting.common import FOOTER, farm_info, money, slug
from app.services.reporting.document import Column, Figure, ReportDocument, Section, Table, Unit
from app.services.request_scope import FarmScope
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_now, local_date_sql
from app.utils.numbers import to_decimal
from app.utils.user_display import name_for_user

ZERO = Decimal('0')
_METHOD_NAMES = {'mpesa': 'M-Pesa', 'm-pesa': 'M-Pesa', 'cash': 'Cash', 'bank': 'Bank', 'cheque': 'Cheque'}


@dataclass(frozen=True)
class _Account:
    """Where one kind of buyer keeps its sales, payments and balance."""
    id: int
    name: str
    balance_now: Decimal
    sale_table: type
    sale_owner: object       # column the sale rows belong to the buyer by
    sale_litres: object
    sale_rate: object
    sale_amount: object
    payment_owner: object    # Transaction column the payments and adjustments belong to the buyer by


def _account(tenant_id: int, buyer_id: int) -> _Account:
    customer = db.session.query(Customer).filter_by(id=buyer_id, tenant_id=tenant_id).first()
    if customer is not None:
        return _Account(
            id=customer.id, name=customer.name, balance_now=to_decimal(customer.account_balance),
            sale_table=Delivery, sale_owner=Delivery.customer_id, sale_litres=Delivery.billable_liters,
            sale_rate=Delivery.price_per_liter, sale_amount=Delivery.total_price,
            payment_owner=Transaction.customer_id,
        )
    buyer = db.session.query(Buyer).filter_by(id=buyer_id, tenant_id=tenant_id).first()
    if buyer is None:
        raise ApiError(ErrorCode.NOT_FOUND, 'Customer/Buyer not found.', fields={'buyer_id': 'not_found'})
    return _Account(
        id=buyer.id, name=buyer.name, balance_now=to_decimal(BuyerService.get_buyer_balance(buyer.id, tenant_id)),
        sale_table=SalesLedger, sale_owner=SalesLedger.buyer_id, sale_litres=SalesLedger.liters_sold,
        sale_rate=SalesLedger.price_per_liter, sale_amount=SalesLedger.total_cost,
        payment_owner=Transaction.buyer_id,
    )


def _payment_filters(tenant_id: int, account: _Account) -> list:
    return [
        Transaction.tenant_id == tenant_id, account.payment_owner == account.id,
        Transaction.transaction_type == TransactionType.PAYMENT,
        Transaction.status == TransactionStatus.POSTED.value,
    ]


def _sales_after(tenant_id: int, account: _Account, end: date) -> Decimal:
    table = account.sale_table
    return to_decimal(db.session.query(func.coalesce(func.sum(account.sale_amount), 0)).filter(
        table.tenant_id == tenant_id, account.sale_owner == account.id, table.date > end,
    ).scalar())


def _payments_after(tenant_id: int, account: _Account, end: date) -> Decimal:
    day = local_date_sql(Transaction.timestamp)
    return to_decimal(db.session.query(func.coalesce(func.sum(Transaction.amount), 0)).filter(
        *_payment_filters(tenant_id, account), day > end,
    ).scalar())


def _adjustment_filters(tenant_id: int, account: _Account) -> list:
    return [
        Transaction.tenant_id == tenant_id, account.payment_owner == account.id,
        Transaction.adjustment_reason.isnot(None), Transaction.status == TransactionStatus.POSTED.value,
    ]


def _adjusted_after(tenant_id: int, account: _Account, end: date) -> Decimal:
    return to_decimal(db.session.query(func.coalesce(func.sum(signed_amount_sql()), 0)).filter(
        *_adjustment_filters(tenant_id, account), local_date_sql(Transaction.timestamp) > end,
    ).scalar())


def _adjustments(tenant_id: int, account: _Account, start: date, end: date) -> list:
    day = local_date_sql(Transaction.timestamp)
    return db.session.query(
        Transaction.id, day.label('day'), signed_amount_sql().label('amount'), Transaction.adjustment_reason.label('reason'),
        Transaction.adjustment_note.label('note'), Transaction.recorded_by,
    ).filter(*_adjustment_filters(tenant_id, account), day.between(start, end)).order_by(day, Transaction.id).all()


def _adjustment_details(row, people: dict) -> str:
    name = name_for_user(people.get(row.recorded_by))
    text = describe(row.reason, row.note)
    return f'{text} (by {name})' if name else text


def _sales(tenant_id: int, account: _Account, start: date, end: date) -> list:
    table = account.sale_table
    return db.session.query(
        table.id, table.date, account.sale_litres.label('litres'), account.sale_rate.label('rate'),
        account.sale_amount.label('amount'),
    ).filter(
        table.tenant_id == tenant_id, account.sale_owner == account.id, table.date.between(start, end),
    ).order_by(table.date, table.id).all()


def _payments(tenant_id: int, account: _Account, start: date, end: date) -> list:
    day = local_date_sql(Transaction.timestamp)
    return db.session.query(
        Transaction.id, day.label('day'), Transaction.amount, Transaction.reference_code, Transaction.payment_method,
    ).filter(
        *_payment_filters(tenant_id, account), day.between(start, end),
    ).order_by(day, Transaction.timestamp, Transaction.id).all()


def _payment_details(row) -> str:
    method = _METHOD_NAMES.get((row.payment_method or '').strip().lower(), (row.payment_method or '').strip())
    parts = ['Payment received'] + ([method] if method else [])
    text = ' – '.join(parts)
    return f'{text} (ref {row.reference_code})' if row.reference_code else text


COLUMNS = (
    Column('date', 'Date', Unit.DATE),
    Column('details', 'Details'),
    Column('litres', 'Litres', Unit.LITRES),
    Column('rate', 'Price per litre (KES)', Unit.KES_PER_LITRE),
    Column('charged', 'Charged (KES)', Unit.KES),
    Column('paid', 'Paid (KES)', Unit.KES),
    Column('balance', 'Balance (KES)', Unit.KES),
)
# Only on a statement that has an adjustment: up is positive, down negative.
ADJUSTED = Column('adjusted', 'Adjusted (KES)', Unit.KES)
# Same day: an opening balance, the milk, the money paid for it, then the other adjustments.
OPENING, SALE, PAYMENT, ADJUSTMENT = range(4)


def build(scope: FarmScope, buyer_id: int, start: date, end: date, *, generated_at=None) -> ReportDocument:
    tenant_id = scope.tenant_id
    account = _account(tenant_id, buyer_id)
    sales = _sales(tenant_id, account, start, end)
    payments = _payments(tenant_id, account, start, end)
    adjustments = _adjustments(tenant_id, account, start, end)
    people = UserRepository.by_ids({row.recorded_by for row in adjustments} - {None}, tenant_id)

    total_litres = sum((to_decimal(row.litres) for row in sales), ZERO)
    total_charged = sum((to_decimal(row.amount) for row in sales), ZERO)
    total_paid = sum((to_decimal(row.amount) for row in payments), ZERO)
    total_adjusted = sum((to_decimal(row.amount) for row in adjustments), ZERO)
    closing = (account.balance_now - _sales_after(tenant_id, account, end) + _payments_after(tenant_id, account, end)
               - _adjusted_after(tenant_id, account, end))
    opening = closing - total_charged + total_paid - total_adjusted

    lines = [(row.date, SALE, row.id, row) for row in sales] + [(row.day, PAYMENT, row.id, row) for row in payments] + [
        (row.day, OPENING if row.reason == AdjustmentReason.OPENING_BALANCE else ADJUSTMENT, row.id, row) for row in adjustments]
    lines.sort(key=lambda line: line[:3])

    rows = [{'date': start, 'details': 'Opening balance', 'litres': None, 'rate': None,
             'charged': None, 'paid': None, 'adjusted': None, 'balance': money(opening)}]
    balance = opening
    for day, kind, _, row in lines:
        amount = to_decimal(row.amount)
        if kind == SALE:
            balance += amount
            rows.append({'date': day, 'details': 'Milk supplied', 'litres': money(row.litres),
                         'rate': money(row.rate), 'charged': money(amount), 'paid': None, 'adjusted': None,
                         'balance': money(balance)})
        elif kind == PAYMENT:
            balance -= amount
            rows.append({'date': day, 'details': _payment_details(row), 'litres': None, 'rate': None,
                         'charged': None, 'paid': money(amount), 'adjusted': None, 'balance': money(balance)})
        else:
            balance += amount
            rows.append({'date': day, 'details': _adjustment_details(row, people), 'litres': None, 'rate': None,
                         'charged': None, 'paid': None, 'adjusted': money(amount), 'balance': money(balance)})

    totals = {'date': None, 'details': 'Totals and closing balance', 'litres': money(total_litres), 'rate': None,
              'charged': money(total_charged), 'paid': money(total_paid), 'adjusted': money(total_adjusted),
              'balance': money(closing)}

    balance_note = 'A positive balance is owed to the farm; a negative balance is a credit held for the buyer.'
    summary = Section(key='summary', title='Summary', figures=(
        Figure('opening_balance', f'Opening balance on {_day(start)}', money(opening), Unit.KES),
        Figure('litres_supplied', 'Milk supplied', money(total_litres), Unit.LITRES),
        Figure('total_charged', 'Charged for milk', money(total_charged), Unit.KES),
        Figure('total_paid', 'Payments received', money(total_paid), Unit.KES),
        *((Figure('total_adjusted', 'Balance adjustments', money(total_adjusted), Unit.KES),) if adjustments else ()),
        Figure('closing_balance', f'Closing balance on {_day(end)}', money(closing), Unit.KES, note=balance_note),
    ))
    transactions = Section(key='transactions', title='Transactions', tables=(
        Table(key='lines', title='Sales and payments', columns=(*COLUMNS[:-1], ADJUSTED, COLUMNS[-1]) if adjustments else COLUMNS, rows=tuple(rows), totals=totals,
              note=None if lines else 'No sales or payments in this period.'),
    ))

    generated_at = generated_at or farm_now()
    return ReportDocument(
        kind='buyer_statement',
        title='Buyer statement',
        farm=farm_info(scope),
        period_start=start,
        period_end=end,
        generated_at=generated_at,
        details=(
            ('Buyer', account.name),
            ('Statement period', f'{_day(start)} to {_day(end)}'),
            ('Generated', generated_at.strftime('%d %b %Y, %H:%M')),
        ),
        sections=(summary, transactions),
        footer=FOOTER,
        file_stem=f'statement_{slug(account.name, f"buyer_{account.id}")}_{start.isoformat()}_{end.isoformat()}',
        csv_table='lines',
        meta={'buyer': {'id': account.id, 'name': account.name}},
    )


def _day(value: date) -> str:
    return value.strftime('%d %b %Y')
