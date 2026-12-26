from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

import pytest

from engine.stockouts import (
    SeriesKey,
    SkuStockHistory,
    Status,
    StockCount,
    derive_sku_stockouts,
)
from engine.synthetic import (
    MIN_DAYS,
    MIN_STOCKOUT_DAYS,
    Archetype,
    SeriesSpec,
    SyntheticHistory,
    simulate,
)

START = date(2024, 1, 1)
STEADY = SeriesSpec(Archetype.STEADY, 12, 7, Decimal(24), Decimal(12))
INTERMITTENT = SeriesSpec(Archetype.INTERMITTENT, 0.3, 21, Decimal(6), Decimal(6))
SEASONAL = SeriesSpec(Archetype.SEASONAL, 12, 7, Decimal(24), Decimal(12), peak_day_of_year=350)
SPECS = [STEADY, INTERMITTENT, SEASONAL, replace(STEADY, fractional=True)]


def run(spec: SeriesSpec, seed: str = "1") -> SyntheticHistory:
    return simulate(spec, start=START, days=MIN_DAYS, seed=seed)


@pytest.mark.parametrize("spec", SPECS)
def test_the_seed_decides_the_history(spec: SeriesSpec) -> None:
    assert run(spec) == run(spec)
    assert run(spec) != run(spec, "2")


@pytest.mark.parametrize("inject", [True, False])
@pytest.mark.parametrize("spec", SPECS)
def test_stock_sales_and_receipts_balance_every_day(spec: SeriesSpec, inject: bool) -> None:
    history = run(replace(spec, inject_stockouts=inject))
    received: dict[date, Decimal] = {}
    for purchase in history.purchases:
        if purchase.received is not None:
            assert purchase.received >= purchase.ordered + timedelta(days=spec.lead_time_days)
            received[purchase.received] = received.get(purchase.received, 0) + purchase.quantity
        assert purchase.quantity >= spec.moq and purchase.quantity % spec.pack_size == 0
    for index in range(1, MIN_DAYS):
        available = history.on_hand[index - 1] + received.get(history.day(index), 0)
        assert history.sales[index] == min(history.demand[index], available)
        assert history.on_hand[index] == available - history.sales[index]


@pytest.mark.parametrize("seed", ["1", "2", "3", "4", "5"])
@pytest.mark.parametrize("spec", SPECS)
def test_stockouts_happen_when_injected_and_only_then(spec: SeriesSpec, seed: str) -> None:
    assert run(spec, seed).stockouts() == ()
    history = run(replace(spec, inject_stockouts=True), seed)
    lengths = [(last - first).days + 1 for first, last in history.stockouts()]
    assert lengths and max(lengths) >= MIN_STOCKOUT_DAYS


def test_a_stockout_hides_demand_that_the_history_still_knows() -> None:
    history = run(replace(STEADY, inject_stockouts=True))
    first, last = history.stockouts()[0]
    hidden = slice((first - START).days + 1, (last - START).days + 1)
    assert set(history.sales[hidden]) == {Decimal(0)}
    assert sum(history.demand[hidden]) > 0


@pytest.mark.parametrize("spec", SPECS)
def test_the_stockout_derivation_finds_the_injected_periods(spec: SeriesSpec) -> None:
    history = run(replace(spec, inject_stockouts=True))
    counts = [StockCount(history.day(i), level) for i, level in enumerate(history.on_hand)]
    result = derive_sku_stockouts(SkuStockHistory(SeriesKey("i", "l"), counts))
    assert result.status is Status.OK
    assert tuple((p.start, p.end) for p in result.periods) == history.stockouts()


def test_each_archetype_has_its_shape() -> None:
    def idle(history: SyntheticHistory) -> float:
        return sum(d == 0 for d in history.demand) / MIN_DAYS

    assert idle(run(STEADY)) < 0.05
    assert idle(run(INTERMITTENT)) > 0.7
    seasonal = run(SEASONAL)
    by_month: dict[int, Decimal] = {}
    for index, wanted in enumerate(seasonal.demand):
        month = seasonal.day(index).month
        by_month[month] = by_month.get(month, Decimal(0)) + wanted
    assert by_month[12] > 3 * by_month[6]  # the peak is in December


def test_quantities_are_whole_unless_the_item_is_fractional() -> None:
    assert all(d % 1 == 0 for d in run(STEADY).demand)
    fractional = run(replace(STEADY, fractional=True)).sales
    assert any(d % 1 for d in fractional)
    assert all(d * 1000 % 1 == 0 for d in fractional)


def test_purchases_are_in_order_and_one_can_be_open() -> None:
    histories = [run(STEADY, str(seed)) for seed in range(30)]
    for history in histories:
        assert all(a.ordered < b.ordered for a, b in pairwise(history.purchases))
        assert all(p.received is not None for p in history.purchases[:-1])
    assert any(history.purchases[-1].received is None for history in histories)


def test_impossible_requests_are_refused() -> None:
    with pytest.raises(ValueError, match="days"):
        simulate(STEADY, start=START, days=MIN_DAYS - 1, seed="1")
    for change in (
        {"daily_mean": 0},
        {"daily_mean": float("nan")},
        {"lead_time_days": 0},
        {"peak_day_of_year": 0},
        {"moq": Decimal(0)},
        {"pack_size": Decimal("0.0001")},
    ):
        with pytest.raises(ValueError):
            replace(STEADY, **change)
