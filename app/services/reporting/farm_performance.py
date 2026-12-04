"""The farm performance report for a bank or SACCO: herd, production, finance and unit economics
over a period, with a month-by-month table.

Every figure comes from an existing calculation: production from the production period totals,
money in and costs from the ledger period totals (cash basis, app/services/ledger_classification.py),
and unit economics exactly as GET /api/reports/dairy-unit-economics returns them (passed in by the
route). Only the month-by-month litres sold are summed here, with the columns unit economics uses.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Date, DateTime, cast, func

from app import db
from app.models.finance import Delivery, SalesLedger
from app.repositories.period_totals_repo import LedgerTotalsRepository, ProductionTotalsRepository
from app.schemas.ledger_filters import LedgerFilters
from app.schemas.production_filters import ProductionFilters
from app.services.ledger_account_scope import LedgerAccountScopeResolver
from app.services.period_amounts import LedgerAmounts, ProductionAmounts
from app.services.period_resolver import DateRange, Level
from app.services.reporting.common import FOOTER, farm_info, money, months_after, require_ordered
from app.services.reporting.document import Column, Figure, ReportDocument, Section, Table, Unit
from app.services.request_scope import FarmScope
from app.services.subscription_service import active_cows
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_now
from app.utils.numbers import to_decimal

DEFAULT_MONTHS = 12
MAX_MONTHS = 24
ZERO = Decimal('0')


def resolve_period(start: Optional[date], end: Optional[date], today: date) -> tuple[date, date]:
    """Defaults: up to today, from the first day of the month 11 months earlier (12 calendar
    months, this one included). At most 24 months."""
    end = end or today
    start = start or months_after(end.replace(day=1), -(DEFAULT_MONTHS - 1))
    require_ordered(start, end)
    if months_after(start, MAX_MONTHS) <= end:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f'The report covers at most {MAX_MONTHS} months.',
                       fields={'start_date': 'range_too_long'}, max_months=MAX_MONTHS)
    return start, end


def _month_starts(start: date, end: date) -> list[date]:
    months, month = [], start.replace(day=1)
    while month <= end:
        months.append(month)
        month = months_after(month, 1)
    return months


def _month_of(column):
    return cast(func.date_trunc('month', cast(column, DateTime)), Date)


def _litres_sold_by_month(tenant_id: int, start: date, end: date) -> dict[date, Decimal]:
    """Billable litres delivered to customers plus litres sold to buyers, as unit economics counts them."""
    totals: dict[date, Decimal] = {}
    for table, litres in ((Delivery, Delivery.billable_liters), (SalesLedger, SalesLedger.liters_sold)):
        month = _month_of(table.date)
        rows = db.session.query(month, func.coalesce(func.sum(litres), 0)).filter(
            table.tenant_id == tenant_id, table.date.between(start, end),
        ).group_by(month).all()
        for key, value in rows:
            key = key.date() if isinstance(key, datetime) else key
            totals[key] = totals.get(key, ZERO) + to_decimal(value)
    return totals


def _by_month(rows) -> dict:
    return {keys[0]: amounts for keys, amounts in rows}


def _number(value) -> Optional[Decimal]:
    return None if value is None else to_decimal(str(value))


def build(scope: FarmScope, start: date, end: date, *, unit_economics: dict, generated_at=None) -> ReportDocument:
    date_range = DateRange(start, end)
    ledger_filters = LedgerFilters()
    accounts = LedgerAccountScopeResolver.resolve(scope, ledger_filters)

    production = ProductionTotalsRepository.totals(scope, ProductionFilters(), date_range=date_range)
    production_months = _by_month(ProductionTotalsRepository.aggregate(
        scope, ProductionFilters(), date_range=date_range, group_levels=(Level.MONTH,)))
    ledger = LedgerTotalsRepository.totals(scope, ledger_filters, accounts, date_range=date_range)
    ledger_months = _by_month(LedgerTotalsRepository.aggregate(
        scope, ledger_filters, accounts, date_range=date_range, group_levels=(Level.MONTH,)))
    costs = LedgerTotalsRepository.expenses_by_category(scope, ledger_filters, accounts, date_range=date_range)
    sold_months = _litres_sold_by_month(scope.tenant_id, start, end)
    operational = unit_economics['operational']
    receivables = unit_economics['receivables']

    milking_cows = (Decimal(production.cow_days) / production.milking_days) if production.milking_days else None

    herd = Section(key='herd', title='Herd', figures=(
        Figure('active_animals', 'Active animals (today)', active_cows(scope.tenant_id), Unit.COUNT),
        Figure('average_milking_cows', 'Cows milked per day (average)',
               None if milking_cows is None else milking_cows.quantize(Decimal('0.1')), Unit.NUMBER,
               note='Average number of cows with a milk record on each day milk was recorded.'),
    ))

    production_section = Section(key='production', title='Milk production', figures=(
        Figure('litres_produced', 'Milk produced', money(production.litres), Unit.LITRES),
        Figure('litres_sold', 'Milk sold', _number(operational['liters_sold_total']), Unit.LITRES,
               note='Billable litres delivered to customers plus litres sold to buyers.'),
        Figure('days_recorded', 'Days with milk records', production.milking_days, Unit.COUNT),
        Figure('daily_average_litres', 'Average milk per day', _rounded(production.avg_litres_per_day), Unit.LITRES,
               note='Over the days with milk records.'),
        Figure('litres_per_milking_cow', 'Milk per milking cow per day', _rounded(production.avg_litres_per_cow_day),
               Unit.LITRES),
    ))

    cost_rows = tuple(
        {'category': category, 'amount': money(amount),
         'share': (amount / ledger.expenses * 100).quantize(Decimal('0.1')) if ledger.expenses else None}
        for category, amount in costs
    )
    finance = Section(key='finance', title='Finance', figures=(
        Figure('money_in', 'Money received', money(ledger.income), Unit.KES),
        Figure('costs', 'Costs', money(ledger.expenses), Unit.KES),
        Figure('net_profit', 'Net profit', money(ledger.net), Unit.KES, note='Money received less costs.'),
        Figure('margin', 'Net margin', None if ledger.margin_pct is None else ledger.margin_pct.quantize(Decimal('0.1')),
               Unit.PERCENT),
    ), tables=(
        Table(key='costs_by_category', title='Costs by category', columns=(
            Column('category', 'Category'), Column('amount', 'Amount (KES)', Unit.KES),
            Column('share', 'Share of costs (%)', Unit.PERCENT),
        ), rows=cost_rows, totals={'category': 'Total costs', 'amount': money(ledger.expenses),
                                   'share': Decimal('100.0') if ledger.expenses else None},
            note=None if cost_rows else 'No costs recorded in this period.'),
    ), notes=(
        'Cash basis: money received is sales revenue and payments actually received in the period; '
        'milk billed but not yet paid for is not counted.',
    ))

    unit_section = Section(key='unit_economics', title='Unit economics', figures=(
        Figure('milk_revenue_billed', 'Milk sales billed', _number(operational['revenue_total_kes']), Unit.KES),
        Figure('production_costs', 'Direct production costs', _number(operational['production_cost_total_kes']), Unit.KES),
        Figure('production_cost_per_litre', 'Production cost per litre sold',
               _number(operational['production_cost_per_liter_kes']), Unit.KES_PER_LITRE),
        Figure('gross_margin_per_litre', 'Gross margin per litre sold',
               _number(operational['gross_margin_per_liter_kes']), Unit.KES_PER_LITRE),
        Figure('owed_by_buyers', 'Owed by buyers (today)', _number(receivables['current_outstanding_kes']), Unit.KES),
    ), notes=(
        'Milk billed to buyers less direct production (cost of goods sold) costs, per litre sold. '
        'This differs from net profit above, which is money received less all costs.',
    ))

    month_rows, totals = [], {'litres_produced': ZERO, 'litres_sold': ZERO, 'money_in': ZERO, 'costs': ZERO}
    for month in _month_starts(start, end):
        produced = production_months.get(month, ProductionAmounts()).litres
        sold = sold_months.get(month, ZERO)
        amounts = ledger_months.get(month, LedgerAmounts())
        month_rows.append({'month': month.strftime('%b %Y'), 'litres_produced': money(produced),
                           'litres_sold': money(sold), 'money_in': money(amounts.income),
                           'costs': money(amounts.expenses), 'net': money(amounts.net)})
        for key, value in (('litres_produced', produced), ('litres_sold', sold),
                           ('money_in', amounts.income), ('costs', amounts.expenses)):
            totals[key] += value
    monthly = Section(key='monthly', title='Month by month', tables=(
        Table(key='monthly', title='Month by month', columns=(
            Column('month', 'Month'),
            Column('litres_produced', 'Milk produced (L)', Unit.LITRES),
            Column('litres_sold', 'Milk sold (L)', Unit.LITRES),
            Column('money_in', 'Money received (KES)', Unit.KES),
            Column('costs', 'Costs (KES)', Unit.KES),
            Column('net', 'Net profit (KES)', Unit.KES),
        ), rows=tuple(month_rows), totals={
            'month': 'Total', **{key: money(value) for key, value in totals.items()},
            'net': money(totals['money_in'] - totals['costs']),
        }),
    ))

    generated_at = generated_at or farm_now()
    farm = farm_info(scope)
    details = (('Location', farm.location),) if farm.location else ()
    return ReportDocument(
        kind='farm_performance',
        title='Farm performance report',
        farm=farm,
        period_start=start,
        period_end=end,
        generated_at=generated_at,
        details=details + (
            ('Report period', f'{start.strftime("%d %b %Y")} to {end.strftime("%d %b %Y")}'),
            ('Generated', generated_at.strftime('%d %b %Y, %H:%M')),
        ),
        sections=(herd, production_section, finance, unit_section, monthly),
        footer=FOOTER,
        file_stem=f'farm_performance_{start.isoformat()}_{end.isoformat()}',
        csv_table='monthly',
    )


def _rounded(value) -> Optional[Decimal]:
    return None if value is None else money(value)
