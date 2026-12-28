"""Which model forecasts an item (FR-C3).

Pure Python, no Django. The calibration tier decides how a model is chosen:

* CALIBRATED and SEASONAL: by backtest. Every model that `candidates` names forecasts the same past
  weeks of the item, next to the naive baseline, and the one with the lowest pinball loss is chosen.
  It has to beat the baseline; otherwise the baseline itself makes the forecast.
* BASELINE: by rule, see `default_model`. There is too little history to compare models, so the
  forecast has low confidence.
* A higher tier whose backtest is INSUFFICIENT_DATA (a long stockout leaves too few past dates to
  compare) also gets its default model. The reason says so, and the forecast has low confidence.

Rules of the comparison
-----------------------
* Only a model that forecast every past date can win. One that missed some was measured on other
  weeks, so its loss cannot be compared. The backtest keeps it, with what it missed.
* On a tie the baseline wins, then the model that comes first in the backtest.
* A model with covariates competes next to the same model without them, and with exchange rates on
  top of holidays next to the one with holidays only. It can only win if those with fewer covariates
  forecast every past date too and lost, so covariates are kept only where they earned it. Items
  below the CALIBRATED tier have no backtest and get none.
* The loss is that of the past. It is the best guess about the next weeks, not a promise.

The candidates
--------------
* `arima_011` is the one that takes covariates. On one to two years of history its backtest takes
  about 0.1 seconds per item without them and 0.3 more with three, most of the time of a run.
* `auto_arima` is not one. On a year or more of history its backtest takes 0.9 to 1.9 seconds
  per item, which for 5,000 items is more than a run may take, and longer with covariates. With
  them its forecast can also differ between processors (tests/golden/README.md).
  On 108 synthetic items it lowered the mean loss relative to the baseline by 0.01.
* `naive` is not one because the baseline is the same method.
* The caller can add models, such as Chronos-2 for a client that has it switched on.

The seasonal gate (FR-C5)
-------------------------
A model with yearly terms (`Forecaster.seasonal`) may forecast only an item of the SEASONAL tier,
which has two years of history. `candidates` adds these models for that tier only, and
`choose_model` refuses a backtest that has one for a lower tier. The gate follows the tier the item
has now, so one that drops a tier because its data is stale loses them too. Without a backtest the
default model has no yearly terms at any tier.

The backtest of a SEASONAL item (`backtest_config`) takes its past dates from a whole year. At the
older ones a seasonal model sees less than two years. That is the test itself: it learns one year
and is judged on the next. The forecast that counts is made from the full history.

On 280 synthetic items with two to three years of history, the mean loss relative to the baseline
in the weeks after the history fell from 0.79 to 0.69. It fell most for items with a smooth
yearly pattern, not for those with one peak of a few weeks, and stayed the same for items without a
pattern. Real demand may differ.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum

from engine.backtest import (
    BASELINE_MODEL,
    DEFAULT_BACKTEST_CONFIG,
    SEASONAL_BACKTEST_CONFIG,
    BacktestConfig,
    BacktestResult,
    BacktestStatus,
)
from engine.forecasting import ForecastRequest, ForecastResult, registry
from engine.tiers import Tier
from engine.weekly import WeeklySeries

CANDIDATES = ("auto_ets", "croston", "adida", "imapa", "tsb", "arima_011")
SEASONAL_CANDIDATES = ("seasonal_ets", "seasonal_naive")

INTERMITTENT = "tsb"
INTERMITTENT_MIN_WEEKS = 16  # the least that the model accepts; a test compares them
INTERMITTENT_INTERVAL = 1.32


class ChoiceReason(StrEnum):
    TIER_DEFAULT = "TIER_DEFAULT"  # the tier does not allow a choice by backtest
    BACKTEST_NOT_POSSIBLE = "BACKTEST_NOT_POSSIBLE"  # the tier does, the history does not
    BEST_BACKTEST = "BEST_BACKTEST"
    BASELINE_NOT_BEATEN = "BASELINE_NOT_BEATEN"


@dataclass(frozen=True)
class ModelChoice:
    model_name: str
    reason: ChoiceReason
    # The mean pinball loss in the backtest, in stock units, of the model and of the naive baseline
    # on the same weeks. None without a backtest.
    error: Decimal | None = None
    baseline_error: Decimal | None = None
    covariates: tuple[str, ...] = ()  # the names of those that the model gets

    def __post_init__(self) -> None:
        numbers = {self.error is None, self.baseline_error is None}
        if numbers != {not self.by_backtest}:
            raise ValueError(f"{self.reason} does not match the errors")
        if self.covariates and self.reason is not ChoiceReason.BEST_BACKTEST:
            raise ValueError("covariates are kept only when they win a backtest")

    @property
    def by_backtest(self) -> bool:
        return self.reason in (ChoiceReason.BEST_BACKTEST, ChoiceReason.BASELINE_NOT_BEATEN)

    def made(self, result: ForecastResult) -> bool:
        """Whether the forecast comes from the chosen model."""
        return result.model == self.model_name

    def request_for(self, request: ForecastRequest) -> ForecastRequest:
        """The request as the chosen model gets it: without the covariates that did not win."""
        kept = tuple(c for c in request.covariates if c.name in self.covariates)
        if len(kept) != len(self.covariates):
            raise ValueError(f"{request.series.key}: the request lacks a chosen covariate")
        return replace(request, covariates=kept)

    @property
    def low_confidence(self) -> bool:
        """No backtest supports the model."""
        return not self.by_backtest


def default_model(tier: Tier, series: WeeklySeries) -> str:
    """The model for an item without a backtest.

        demand with many weeks without sales    tsb
        other demand at tier 1                  naive
        other demand at tier 2 and 3            auto_ets

    "Many weeks without sales" is the usual limit for intermittent demand: on average more than 1.32
    weeks from one week with sales to the next. TSB is the intermittent model whose forecast falls
    when an item stops selling. It needs 16 observed weeks; a shorter history counts as other
    demand.
    """
    observed = [demand for demand in series.demand if demand is not None]
    with_sales = sum(demand > 0 for demand in observed)
    if (
        len(observed) >= INTERMITTENT_MIN_WEEKS
        and len(observed) > INTERMITTENT_INTERVAL * with_sales
    ):
        return INTERMITTENT
    return "naive" if tier <= Tier.BASELINE else "auto_ets"


def chosen_by_backtest(tier: Tier) -> bool:
    return tier >= Tier.CALIBRATED


def may_use(tier: Tier, model_name: str) -> bool:
    """The seasonal gate: False for a model with yearly terms below the SEASONAL tier."""
    return tier >= Tier.SEASONAL or model_name not in registry.seasonal_names()


def allowed(tier: Tier, result: ForecastResult) -> bool:
    """Whether an item of this tier may have a forecast from the model that made it."""
    return may_use(tier, result.model)


def candidates(tier: Tier) -> tuple[str, ...]:
    """The models that the backtest of an item compares. None where the tier allows no choice."""
    if not chosen_by_backtest(tier):
        return ()
    return CANDIDATES + SEASONAL_CANDIDATES if tier >= Tier.SEASONAL else CANDIDATES


def backtest_config(tier: Tier) -> BacktestConfig:
    return SEASONAL_BACKTEST_CONFIG if tier >= Tier.SEASONAL else DEFAULT_BACKTEST_CONFIG


def choose_model(
    tier: Tier, series: WeeklySeries, backtest: BacktestResult | None = None
) -> ModelChoice:
    """The model for one item. `backtest` is given for the tiers that `chosen_by_backtest` names,
    and only for them."""
    if chosen_by_backtest(tier) != (backtest is not None):
        raise ValueError(f"{series.key}: tier {tier} and the backtest do not match")
    if backtest is None:
        return ModelChoice(default_model(tier, series), ChoiceReason.TIER_DEFAULT)
    if (backtest.key, backtest.data_cutoff) != (series.key, series.as_of):
        raise ValueError(f"{series.key}: the backtest is of {backtest.key}")
    if refused := [m.name for m in backtest.models if not may_use(tier, m.name)]:
        raise ValueError(f"{series.key}: tier {tier} may not use {refused}")
    if backtest.status is not BacktestStatus.OK:
        return ModelChoice(default_model(tier, series), ChoiceReason.BACKTEST_NOT_POSSIBLE)

    losses: dict[tuple[str, tuple[str, ...]], Decimal] = {}
    incomplete = set()
    for model in backtest.models:  # one with fewer covariates comes before one with more
        if model.status is not BacktestStatus.OK or model.accuracy is None:
            incomplete.add(model.name)
            continue
        if model.covariates and model.name in incomplete:
            continue  # nothing shows what the covariates add
        losses[model.name, model.covariates] = model.accuracy.pinball
    # min() keeps the first of equals, and the baseline is always the first model of a backtest.
    best = min(losses, key=losses.__getitem__)
    baseline = (BASELINE_MODEL, ())
    reason = ChoiceReason.BASELINE_NOT_BEATEN if best == baseline else ChoiceReason.BEST_BACKTEST
    name, covariates = best
    return ModelChoice(name, reason, losses[best], losses[baseline], covariates)
