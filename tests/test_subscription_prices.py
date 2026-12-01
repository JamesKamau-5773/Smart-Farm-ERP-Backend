"""The price table and tiers (no database)."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from app.services import subscription_prices as prices


@pytest.mark.parametrize('cows,tier', [
    (0, prices.SMALL), (1, prices.SMALL), (10, prices.SMALL),
    (11, prices.MEDIUM), (30, prices.MEDIUM),
    (31, prices.LARGE), (500, prices.LARGE),
])
def test_tier_follows_active_cows(cows, tier):
    assert prices.launch_table().tier_for(cows).name == tier


@pytest.mark.parametrize('tier,monthly,yearly', [
    (prices.SMALL, 1500, 15000), (prices.MEDIUM, 2500, 25000), (prices.LARGE, 4000, 40000),
])
def test_launch_prices(tier, monthly, yearly):
    table = prices.launch_table()
    assert prices.quote_kes(table.tier(tier), 1) == Decimal(monthly)
    assert prices.quote_kes(table.tier(tier), 12) == Decimal(yearly)


def test_quotes_whole_years_at_the_yearly_price():
    small = prices.launch_table().tier(prices.SMALL)
    assert prices.quote_kes(small, 3) == Decimal('4500')
    assert prices.quote_kes(small, 14) == Decimal('18000')
    assert prices.quote_kes(small, 24) == Decimal('30000')
    with pytest.raises(ValueError):
        prices.quote_kes(small, 0)


def test_tiers_cover_every_count_without_overlap():
    for table in prices.PRICE_TABLES:
        for count in range(1, 200):
            assert sum(tier.fits(count) for tier in table.tiers) == 1


def test_a_later_table_applies_from_its_effective_day(monkeypatch):
    launch = prices.launch_table()
    raised = replace(launch, effective_from=date(2027, 6, 1), tiers=tuple(
        replace(tier, monthly_kes=tier.monthly_kes + 500) for tier in launch.tiers))
    monkeypatch.setattr(prices, 'PRICE_TABLES', (launch, raised))

    assert prices.table_on(date(2027, 5, 31)) is launch
    assert prices.table_on(date(2027, 6, 1)) is raised
    assert prices.table_on(date(2020, 1, 1)) is launch
