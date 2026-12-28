"""Rolling-origin backtest: how well a model would have forecast the past (FR-C3, AC-6).

Pure Python, no Django. The history is cut at several past weeks (the origins). At each origin a
model sees only the weeks before it and forecasts the weeks after it, which are then compared with
what was sold. Every model is measured next to the naive baseline on the same weeks. The numbers
describe the past of one item; they promise nothing about its future.

Origins
-------
* The newest origin leaves exactly one horizon of history to compare with. Older ones lie
  `step_weeks` apart, up to `max_origins`, and each keeps at least `min_train_weeks` before it.
* A stockout week is not compared: what customers wanted is unknown. An origin with no week to
  compare, or with too little demand known before it for the baseline, is left out.
* With fewer than `min_origins` the backtest is INSUFFICIENT_DATA. It has no numbers then.

What a model may see
--------------------
A request at an origin has the weekly series up to that week and nothing later. Two limits:

* Records are used as they are now. A sale that was entered late is seen as if it had been on time,
  and a later stock count can have decided that an earlier week was a stockout.
* A covariate that is known in advance, such as a holiday, has its real future values. Of any other,
  such as an exchange rate, the model sees the last value before the origin, repeated.

Covariates
----------
A model that takes covariates is measured several times on a request that has some: without them,
with the first group, with the first two groups and so on (`Covariate.group`, in the order of the
request). `ModelBacktest.covariates` tells them apart. So a group is judged by what it adds to those
before it, on the same weeks. A model that takes none never gets any.

Measures
--------
All are means over the compared weeks, computed with exact decimals and rounded to 6 of them. Lower
is better.

* Pinball loss, in stock units, for the low, median and high quantile. For a quantile q at level L
  and sales y it is L * (y - q) if y >= q, and (1 - L) * (q - y) otherwise. `pinball` is the mean of
  the three and judges the whole range, not only its middle.
* MASE: the mean absolute error of the median, divided by the scale of the item. `scaled_pinball` is
  the pinball loss divided by the same scale. Both can be compared between items.
* The scale is the mean absolute change from one week to the next before the first origin, so no
  compared week is in it and all models of an item share it. If demand never changed there, or no
  two weeks in a row are known, there is no scale and both scaled measures are None.

A MASE above 1 does not mean "worse than the baseline": the scale is an error one week ahead, and
the errors here are up to a horizon ahead. Compare with the `baseline` accuracy for that.

Status (rule 3: loud failure)
-----------------------------
A model that could not forecast at some origins is PARTIAL, with the reason for each of them. Its
`baseline` is measured on the same weeks as the model, so the two stay comparable; two PARTIAL
models may not be, because they can cover different weeks. An exception from a model is not caught
here, as in `Forecaster.forecast`.

The caller runs the calibration tier gate first, as for a forecast. This module does not choose a
model.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from itertools import pairwise

from engine.forecasting import (
    Covariate,
    Forecaster,
    ForecastRequest,
    ForecastResult,
    ForecastStatus,
    Parameter,
    PeriodForecast,
    QuantileLevels,
    registry,
)
from engine.stockouts import SeriesKey, Status

BASELINE_MODEL = "naive_baseline"
_QUANTUM = Decimal("0.000001")
_MEDIAN = Decimal("0.5")


@dataclass(frozen=True)
class BacktestConfig:
    """Which past weeks are forecast again. The defaults reach back about half a year."""

    max_origins: int = 12
    step_weeks: int = 2
    min_train_weeks: int = 26
    min_origins: int = 3

    def __post_init__(self) -> None:
        for name in ("max_origins", "step_weeks", "min_train_weeks", "min_origins"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a whole number of at least 1")
        if self.min_origins > self.max_origins:
            raise ValueError("min_origins must not be above max_origins")


DEFAULT_BACKTEST_CONFIG = BacktestConfig()

# For models with yearly terms. The same number of origins, spread over a year, because a model that
# is right in summer can be wrong in December. Each origin keeps the first full year before it (54
# weeks is what `seasonal_naive` needs), so with two years of history a model learns from the first
# year and is judged on the second.
SEASONAL_BACKTEST_CONFIG = BacktestConfig(step_weeks=4, min_train_weeks=54)


class BacktestStatus(StrEnum):
    OK = "OK"
    PARTIAL = "PARTIAL"  # a model only: it forecast some of the origins
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    FAILED = "FAILED"  # a model only: it forecast no origin and failed at one or more


@dataclass(frozen=True)
class Accuracy:
    """See the module docstring for the measures."""

    weeks: int  # compared weeks; a week counts once for every origin that forecast it
    pinball_low: Decimal
    pinball_median: Decimal
    pinball_high: Decimal
    pinball: Decimal
    mase: Decimal | None
    scaled_pinball: Decimal | None


@dataclass(frozen=True)
class MissedOrigin:
    """An origin that a model could not forecast."""

    cutoff: date
    status: ForecastStatus
    message: str


@dataclass(frozen=True)
class ModelBacktest:
    name: str  # of the model
    parameters: Mapping[str, Parameter]
    library_versions: Mapping[str, str]
    covariates: tuple[str, ...]  # the names of those that the model was given in this test
    status: BacktestStatus
    accuracy: Accuracy | None  # None if it forecast no origin
    baseline: Accuracy | None  # the naive baseline on the same weeks
    missed: tuple[MissedOrigin, ...] = ()

    @property
    def relative_pinball(self) -> Decimal | None:
        """The pinball loss divided by that of the baseline: below 1 beats it.

        None without numbers, and if the baseline was never wrong.
        """
        if self.accuracy is None or self.baseline is None or not self.baseline.pinball:
            return None
        return _divided(self.accuracy.pinball, self.baseline.pinball)


@dataclass(frozen=True)
class BacktestResult:
    """The backtest of one series. `models` is empty unless the status is OK.

    The first of `models` is the baseline itself; the others are in the order they were given, each
    one without covariates and then, if it was measured with them, with more and more groups.
    """

    key: SeriesKey
    status: BacktestStatus
    data_cutoff: date
    horizon_weeks: int
    levels: QuantileLevels
    config: BacktestConfig
    origins: tuple[date, ...] = ()  # the last day that the models saw, oldest first
    scale: Decimal | None = None
    models: tuple[ModelBacktest, ...] = ()
    message: str = ""  # why the status is not OK; for logs, not for the interface


def _divided(value: Decimal, by: Decimal | int) -> Decimal:
    with localcontext(prec=50):
        return (value / by).quantize(_QUANTUM)


def _origins(
    request: ForecastRequest, config: BacktestConfig, baseline: Forecaster
) -> tuple[int, ...]:
    """How many weeks the models see at each origin, oldest first."""
    demand = request.series.demand
    newest = len(demand) - request.horizon_weeks
    cuts = [newest - i * config.step_weeks for i in range(config.max_origins)]
    return tuple(
        cut
        for cut in reversed(cuts)
        if cut >= config.min_train_weeks
        and any(value is not None for value in demand[cut : cut + request.horizon_weeks])
        and sum(value is not None for value in demand[:cut]) >= baseline.min_observed_weeks
    )


def _request_at(request: ForecastRequest, cut: int) -> ForecastRequest:
    """What would have been asked when only the first `cut` weeks had passed."""
    weeks = request.series.weeks[:cut]
    series = replace(
        request.series, weeks=weeks, as_of=weeks[-1].week_start + timedelta(days=6), warnings=()
    )
    end = cut + request.horizon_weeks
    covariates = tuple(
        replace(
            c,
            past=c.past[:cut],
            future=c.past[cut:end] if c.known_ahead else (c.past[cut - 1],) * request.horizon_weeks,
        )
        for c in request.covariates
    )
    return replace(request, series=series, covariates=covariates)


def _scale(demand: Sequence[Decimal | None]) -> Decimal | None:
    changes = [abs(b - a) for a, b in pairwise(demand) if a is not None and b is not None]
    total = sum(changes, Decimal(0))
    return _divided(total, len(changes)) or None if changes else None


def _pinball(actual: Decimal, quantile: Decimal, level: Decimal) -> Decimal:
    error = actual - quantile
    return level * error if error >= 0 else (level - 1) * error


def _accuracy(
    pairs: Sequence[tuple[Decimal, PeriodForecast]], levels: QuantileLevels, scale: Decimal | None
) -> Accuracy:
    def mean(quantile: Callable[[PeriodForecast], Decimal], level: Decimal) -> Decimal:
        losses = (_pinball(actual, quantile(period), level) for actual, period in pairs)
        return _divided(sum(losses, Decimal(0)), len(pairs))

    # str() gives the level as it was written, 0.1, and not the binary number next to it.
    low = mean(lambda p: p.low, Decimal(str(levels.low)))
    median = mean(lambda p: p.median, _MEDIAN)
    high = mean(lambda p: p.high, Decimal(str(levels.high)))
    pinball = _divided(low + median + high, 3)
    return Accuracy(
        weeks=len(pairs),
        pinball_low=low,
        pinball_median=median,
        pinball_high=high,
        pinball=pinball,
        # At the median the pinball loss is half the absolute error.
        mase=None if scale is None else _divided(2 * median, scale),
        scaled_pinball=None if scale is None else _divided(pinball, scale),
    )


@dataclass(frozen=True)
class _Plan:
    """The origins of one series that has enough of them."""

    request: ForecastRequest
    cuts: tuple[int, ...]
    scale: Decimal | None

    def covariate_sets(self) -> list[tuple[Covariate, ...]]:
        """The first group, the first two groups, and so on."""
        offered = self.request.covariates
        groups = list(dict.fromkeys(c.group for c in offered))
        return [
            tuple(c for c in offered if c.group in groups[: count + 1])
            for count in range(len(groups))
        ]

    def asked(self, covariates: tuple[Covariate, ...] = ()) -> list[ForecastRequest]:
        request = replace(self.request, covariates=covariates)
        return [_request_at(request, cut) for cut in self.cuts]

    def measure(self, results: Sequence[ForecastResult], origins: Sequence[int]) -> Accuracy | None:
        """The accuracy over some of the origins, given by their position in `cuts`."""
        demand = self.request.series.demand
        pairs = [
            (actual, period)
            for i in origins
            for actual, period in zip(
                demand[self.cuts[i] : self.cuts[i] + self.request.horizon_weeks],
                results[i].periods,
                strict=True,
            )
            if actual is not None
        ]
        return _accuracy(pairs, self.request.levels, self.scale) if pairs else None

    def judge(
        self, results: Sequence[ForecastResult], baseline: Sequence[ForecastResult], *given: str
    ) -> ModelBacktest:
        answered = [i for i, r in enumerate(results) if r.status is ForecastStatus.OK]
        missed = tuple(
            MissedOrigin(r.data_cutoff, r.status, r.message)
            for r in results
            if r.status is not ForecastStatus.OK
        )
        if not missed:
            status = BacktestStatus.OK
        elif answered:
            status = BacktestStatus.PARTIAL
        elif any(m.status is ForecastStatus.FAILED for m in missed):
            status = BacktestStatus.FAILED
        else:
            status = BacktestStatus.INSUFFICIENT_DATA
        return ModelBacktest(
            name=results[0].model,
            parameters=results[0].parameters,
            library_versions=results[0].library_versions,
            covariates=given,
            status=status,
            accuracy=self.measure(results, answered),
            baseline=self.measure(baseline, answered),
            missed=missed,
        )


_Answers = tuple[ForecastResult, ...]  # one per origin


def _by_series(
    model: Forecaster, plans: Sequence[_Plan], covariates: Sequence[tuple[Covariate, ...]] = ()
) -> list[_Answers]:
    """One call for all series and origins, because some models are much faster in a batch."""
    given = covariates or [()] * len(plans)
    asked = [r for plan, some in zip(plans, given, strict=True) for r in plan.asked(some)]
    results = iter(model.forecast(asked))
    return [tuple(next(results) for _ in plan.cuts) for plan in plans]


def _with_covariates(
    model: Forecaster, plans: Sequence[_Plan]
) -> list[list[tuple[_Answers, tuple[str, ...]]]]:
    """Per plan, the answers with each of its sets of covariates, and the names in the set."""
    sets = [(at, some) for at, plan in enumerate(plans) for some in plan.covariate_sets()]
    found: list[list[tuple[_Answers, tuple[str, ...]]]] = [[] for _ in plans]
    if sets and model.supports_covariates:
        answers = _by_series(model, [plans[at] for at, _ in sets], [some for _, some in sets])
        for (at, some), answer in zip(sets, answers, strict=True):
            found[at].append((answer, tuple(c.name for c in some)))
    return found


def backtest(
    requests: Sequence[ForecastRequest],
    models: Sequence[Forecaster],
    *,
    config: BacktestConfig = DEFAULT_BACKTEST_CONFIG,
) -> tuple[BacktestResult, ...]:
    """One result per request, in order. Each request is the forecast that would be made today.

    The naive baseline always runs and is not given in `models`. A model that takes covariates is
    measured without those of the request and then with more and more of their groups.
    """
    baseline = registry.create(BASELINE_MODEL)
    seen = [(baseline.name, dict(baseline.parameters))]
    for model in models:
        identity = (model.name, dict(model.parameters))
        if identity in seen:
            raise ValueError(f"model {model.name!r} is given twice, or is the baseline")
        seen.append(identity)

    results: dict[int, BacktestResult] = {}
    plans: dict[int, _Plan] = {}
    for index, request in enumerate(requests):
        series = request.series
        cuts = _origins(request, config, baseline)
        enough = series.status is not Status.INSUFFICIENT_DATA and len(cuts) >= config.min_origins
        if enough:
            plans[index] = _Plan(request, cuts, _scale(series.demand[: cuts[0]]))
            continue
        message = f"{len(cuts)} usable origin(s), the backtest needs {config.min_origins}"
        if series.status is Status.INSUFFICIENT_DATA:
            message = "; ".join(e.message for e in series.errors) or "not enough data"
        results[index] = BacktestResult(
            key=series.key,
            status=BacktestStatus.INSUFFICIENT_DATA,
            data_cutoff=series.as_of,
            horizon_weeks=request.horizon_weeks,
            levels=request.levels,
            config=config,
            message=message,
        )
    if plans:
        ready = list(plans.values())
        yardstick = _by_series(baseline, ready)
        plain = [_by_series(model, ready) for model in models]
        with_covariates = [_with_covariates(model, ready) for model in models]
        for at, (index, plan) in enumerate(plans.items()):
            request, base = plan.request, yardstick[at]
            judged = [plan.judge(base, base)]
            for without, given in zip(plain, with_covariates, strict=True):
                judged.append(plan.judge(without[at], base))
                judged += [plan.judge(answers, base, *names) for answers, names in given[at]]
            weeks = request.series.weeks
            results[index] = BacktestResult(
                key=request.series.key,
                status=BacktestStatus.OK,
                data_cutoff=request.series.as_of,
                horizon_weeks=request.horizon_weeks,
                levels=request.levels,
                config=config,
                origins=tuple(weeks[cut - 1].week_start + timedelta(days=6) for cut in plan.cuts),
                scale=plan.scale,
                models=tuple(judged),
            )
    return tuple(results[index] for index in range(len(requests)))
