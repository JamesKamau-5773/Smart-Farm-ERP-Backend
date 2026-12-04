"""The subscription price table: the one place prices and tiers are set.

Three tiers, chosen automatically from the farm's active cows when an amount is quoted or
charged. Every tier has every feature; the tier only sets the price.

A price change is a new ``PriceTable`` appended to ``PRICE_TABLES`` with the farm day it takes
effect. A quote uses the table in effect on the day it is made, so a farm keeps the price it
paid until its next renewal after the change. Each ledger PAYMENT stores the amount quoted and
charged and the table's effective date, so a later change never rewrites history.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional, Tuple


SMALL = 'SMALL'
MEDIUM = 'MEDIUM'
LARGE = 'LARGE'


@dataclass(frozen=True)
class Tier:
    name: str
    min_cows: int
    max_cows: Optional[int]   # None: no upper bound
    monthly_kes: Decimal
    yearly_kes: Decimal

    def fits(self, active_cows: int) -> bool:
        return active_cows >= self.min_cows and (self.max_cows is None or active_cows <= self.max_cows)


@dataclass(frozen=True)
class PriceTable:
    effective_from: date      # the farm day (Africa/Nairobi) it takes effect
    tiers: Tuple[Tier, ...]

    def tier_for(self, active_cows: int) -> Tier:
        # A farm with no active cows yet pays the smallest tier.
        count = max(int(active_cows or 0), self.tiers[0].min_cows)
        return next(tier for tier in self.tiers if tier.fits(count))

    def tier(self, name: str) -> Tier:
        return next(tier for tier in self.tiers if tier.name == name)


# The launch prices. Founding farms keep their tier's price from this table for 12 months.
PRICE_TABLES: Tuple[PriceTable, ...] = (
    PriceTable(effective_from=date(2026, 1, 1), tiers=(
        Tier(SMALL, 1, 10, Decimal('1500'), Decimal('15000')),
        Tier(MEDIUM, 11, 30, Decimal('2500'), Decimal('25000')),
        Tier(LARGE, 31, None, Decimal('4000'), Decimal('40000')),
    )),
)


def table_on(day: date) -> PriceTable:
    """The price table in effect on that farm day (the launch table before any later one)."""
    current = PRICE_TABLES[0]
    for table in PRICE_TABLES:
        if table.effective_from <= day:
            current = table
    return current


def launch_table() -> PriceTable:
    return PRICE_TABLES[0]


def quote_kes(tier: Tier, months: int) -> Decimal:
    """The price of ``months`` months: whole years at the yearly price, the rest monthly."""
    if months < 1:
        raise ValueError('months must be at least 1')
    years, rest = divmod(months, 12)
    return tier.yearly_kes * years + tier.monthly_kes * rest


# What a farm chooses when it pays: one month at the monthly price, or twelve at the yearly price.
MONTHLY = 'MONTHLY'
YEARLY = 'YEARLY'
PLAN_MONTHS = {MONTHLY: 1, YEARLY: 12}


def plan_for_months(months: Optional[int]) -> Optional[str]:
    """The plan a payment of ``months`` months corresponds to (whole years: YEARLY)."""
    if not months:
        return None
    return YEARLY if months % 12 == 0 else MONTHLY
