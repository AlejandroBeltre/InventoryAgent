"""From the records of some items to the outcome of each (FR-C3, FR-C5).

    records -> weekly series -> tier -> (tier 2 and 3: backtest) -> model -> forecast

The backtest also tries the models that take covariates with the holidays of the tenant's country
and the exchange rate that it chose, and the forecast uses them only if they won (FR-C4). A tenant
can have neither; the run records which it had. `engine.selection` chooses the model.

This module calls the engine for many items at once, because some models are much faster that way,
and keeps the items apart when something raises: the call is then repeated for one item at a time,
so that only the items that raise by themselves fail.

A model that fails is not replaced by another one, and neither is a backtest: the item is FAILED.
It reads the tenant's model switches and writes nothing.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

from tenants.context import get_current_tenant
from tenants.forecasters import create_forecaster, switched_on_models

from engine.backtest import BacktestResult, backtest
from engine.calendar_covariates import calendar_covariates
from engine.forecasting import Covariate, Forecaster, ForecastRequest, ForecastResult
from engine.rate_covariates import rate_covariate
from engine.selection import (
    ModelChoice,
    backtest_config,
    candidates,
    choose_model,
    chosen_by_backtest,
)
from engine.tiers import Tier, TierResult, assign_tier
from engine.weekly import (
    PlanningHorizon,
    WeeklySeries,
    build_weekly_series,
    missing_sales_weeks,
)

from .histories import ItemRecords
from .services import ForecastOutcome, UntieredFailure

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Task:
    """An item that its tier allows to forecast."""

    index: int  # its place among the outcomes
    gate: TierResult
    request: ForecastRequest


@dataclass(frozen=True)
class ExchangeRates:
    """How much of `currency` one euro bought, per day up to the cutoff of the run."""

    currency: str
    rates: Mapping[date, float]


class BatchForecaster:
    """Make one per run, inside the tenant's context: the models stay the same for all its items."""

    def __init__(
        self,
        *,
        cutoff: date,
        client_last_sale: date | None,
        holiday_country: str,
        exchange_rate: ExchangeRates | None,
        label: str,
    ) -> None:
        self._cutoff = cutoff
        self._client_last_sale = client_last_sale  # None: the client has no sales at all
        # Every forecast starts with these weeks, so its horizon is longer by them.
        self._missing_weeks = (
            len(missing_sales_weeks(client_last_sale, as_of=cutoff)) if client_last_sale else 0
        )
        self._holiday_country = holiday_country  # "" for none
        self._exchange_rate = exchange_rate
        self._label = label  # for the log
        self._models: dict[str, Forecaster] = {}
        switched_on = switched_on_models(get_current_tenant())
        self._candidates = {
            tier: [self._model(name) for name in (*candidates(tier), *switched_on)]
            for tier in Tier
            if chosen_by_backtest(tier)
        }

    def outcomes(
        self, records: Sequence[ItemRecords], review_periods: Sequence[int]
    ) -> list[ForecastOutcome | UntieredFailure]:
        """One per item, in order. Whatever an item's data or model raises becomes FAILED.

        `review_periods` has the days between two orders of each item, in the same order.
        """
        found: dict[int, ForecastOutcome | UntieredFailure] = {}
        tasks: list[_Task] = []
        for index, (item, days) in enumerate(zip(records, review_periods, strict=True)):
            prepared = self._prepare(index, item, days)
            if isinstance(prepared, _Task):
                tasks.append(prepared)
            else:
                found[index] = prepared

        tested: dict[int, BacktestResult] = {}
        for tier in self._candidates:
            tested |= self._backtests(tier, [t for t in tasks if t.gate.tier is tier], found)
        by_model: dict[str, list[tuple[_Task, ModelChoice]]] = {}
        for task in tasks:
            if task.index not in found:
                choice = choose_model(task.gate.tier, task.request.series, tested.get(task.index))
                by_model.setdefault(choice.model_name, []).append((task, choice))
        for name, group in by_model.items():
            chosen = [
                replace(task, request=choice.request_for(task.request)) for task, choice in group
            ]
            results = self._forecasts(self._model(name), chosen)
            for (task, choice), result in zip(group, results, strict=True):
                found[task.index] = ForecastOutcome(
                    task.gate, task.request, result, choice, tested.get(task.index)
                )
        return [found[index] for index in range(len(records))]

    def _model(self, name: str) -> Forecaster:
        if name not in self._models:
            self._models[name] = create_forecaster(get_current_tenant(), name)
        return self._models[name]

    def _prepare(
        self, index: int, item: ItemRecords, review_period_days: int
    ) -> _Task | ForecastOutcome | UntieredFailure:
        history = item.history
        horizon = (
            None
            if item.lead_time_days is None
            else PlanningHorizon(item.lead_time_days, review_period_days)
        )
        try:
            series = build_weekly_series(
                history, as_of=self._cutoff, client_last_sale=self._client_last_sale
            )
            gate = assign_tier(history, series, purchases=item.purchases, horizon=horizon)
            if horizon is None or not gate.can_forecast:
                return ForecastOutcome(gate)
            horizon_weeks = self._missing_weeks + horizon.weeks
            covariates = self._covariates(gate, series, horizon_weeks)
        except Exception as exc:
            self._log(f"item {history.key.item}, before the model", exc)
            return UntieredFailure(history.key, self._cutoff, type(exc).__name__)
        request = ForecastRequest(series, horizon_weeks, covariates=covariates)
        return _Task(index, gate, request)

    def _covariates(
        self, gate: TierResult, series: WeeklySeries, horizon_weeks: int
    ) -> tuple[Covariate, ...]:
        """What the backtest may try. None without one: covariates have to win it."""
        if not chosen_by_backtest(gate.tier):
            return ()
        found: tuple[Covariate, ...] = ()
        if self._holiday_country:
            found += calendar_covariates(self._holiday_country, series, horizon_weeks)
        if self._exchange_rate is not None:
            name = f"exchange_rate_{self._exchange_rate.currency.lower()}"
            rate = rate_covariate(name, self._exchange_rate.rates, series, horizon_weeks)
            found += () if rate is None else (rate,)  # None: the sales are older than the rates
        return found

    def _backtests(
        self,
        tier: Tier,
        tasks: Sequence[_Task],
        found: dict[int, ForecastOutcome | UntieredFailure],
    ) -> dict[int, BacktestResult]:
        """Of items of one tier, by their place. An item whose backtest raises gets its outcome in
        `found`."""
        models, config = self._candidates[tier], backtest_config(tier)
        answers = _apart(lambda requests: backtest(requests, models, config=config), tasks)
        tested = {}
        for task, answer in zip(tasks, answers, strict=True):
            if isinstance(answer, Exception):
                self._log(f"item {task.gate.key.item}, backtest", answer)
                why = f"backtest: {type(answer).__name__}"
                found[task.index] = ForecastOutcome(task.gate, task.request, failure=why)
            else:
                tested[task.index] = answer
        return tested

    def _forecasts(self, model: Forecaster, tasks: Sequence[_Task]) -> list[ForecastResult]:
        results = []
        for task, answer in zip(tasks, _apart(model.forecast, tasks), strict=True):
            if isinstance(answer, Exception):
                self._log(f"item {task.gate.key.item}, model {model.name}", answer)
                answer = model.failed(task.request, type(answer).__name__)
            results.append(answer)
        return results

    def _log(self, what: str, exc: Exception) -> None:
        log_failure(logger, f"{self._label}, {what}", exc)


def _apart[R](
    call: Callable[[Sequence[ForecastRequest]], Sequence[R]], tasks: Sequence[_Task]
) -> list[R | Exception]:
    """One answer per item, or what the call raised for that item alone."""
    if not tasks:
        return []
    try:
        return list(call([task.request for task in tasks]))
    except Exception as exc:
        if len(tasks) == 1:
            return [exc]
    return [answer for task in tasks for answer in _apart(call, [task])]


def log_failure(log: logging.Logger, what: str, exc: Exception) -> None:
    """The type and the place, never the message: it can quote the client's data."""
    log.error(
        "%s failed: %s\n%s",
        what,
        type(exc).__name__,
        "".join(traceback.format_tb(exc.__traceback__)),
    )
