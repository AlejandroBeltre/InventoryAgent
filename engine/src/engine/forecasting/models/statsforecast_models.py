"""StatsForecast models behind the forecaster interface.

    naive, seasonal_naive, auto_ets, auto_arima      regular demand
    croston, adida, imapa, tsb                       intermittent demand (many weeks without sales)

Covariates: only auto_arima takes them here, and `arima_011` in arima.py. The intermittent-demand
models are covariate-free by design: they see the sizes of the demands and the time between them,
nothing else. Passing covariates to a model that takes none raises UnsupportedCovariatesError.

Stockout weeks (missing values)
-------------------------------
StatsForecast has no missing values. A NaN does not always fail: AutoARIMA answers a forecast of
zero. So no NaN is ever passed to it.

* Every model except seasonal_naive gets the observed weeks only, joined together. No value is made
  up, but the change across a gap counts as the change of one week. Weeks masked at the end of the
  history are forecast too and then dropped, so the forecast is for the right weeks.
* seasonal_naive needs every week in its place, so it reads "the same week a year ago" as the last
  year in which that week was observed. If there is none, the series fails with a message.

Quantiles
---------
* Regular models: the prediction intervals of the library, which are normal and symmetric, so the
  point forecast is the median.
* Intermittent models: the library has no intervals of its own for them, and its conformal ones are
  symmetric. Demand that is mostly zero is not: symmetric intervals put the median at the mean and
  the high quantile too low. The point forecast is therefore repeated from past weeks, as it would
  have been made then, and the quantiles of the signed errors are added to it. The errors of all
  steps of the horizon are pooled, because these models forecast the same value for every week. The
  most extreme value is the largest error seen: a level such as 0.99 needs a long history.
* Demand cannot be negative, so quantiles below zero are set to zero. That is part of the method.

A series that the library cannot forecast becomes a SeriesFailure with the message of the library.
It does not stop the other series and no other model takes its place.

A year is 52 weeks, as in `engine.tiers`. Only seasonal_naive is seasonal: the library's AutoETS
has no seasons this long, and AutoARIMA is too slow with them. Yearly patterns can reach auto_arima
as covariates.
"""

from __future__ import annotations

import importlib
import math
from abc import abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

import numpy as np
from numpy.typing import NDArray

from engine.forecasting.base import (
    Forecaster,
    ForecastRequest,
    Parameter,
    Quantiles,
    SeriesFailure,
)
from engine.forecasting.quantiles import QuantileLevels
from engine.forecasting.registry import registry

Array = NDArray[np.float64]

SEASON = 52
_WARM_UP = 8  # observed weeks before the first past forecast of an intermittent model


class _CannotForecast(Exception):
    """This series has no usable forecast; the message says why."""


class _StatsForecastModel(Forecaster):
    # The packages whose version can change the numbers.
    libraries: ClassVar[tuple[str, ...]] = (
        "statsforecast",
        "coreforecast",
        "numpy",
        "scipy",
        "statsmodels",
    )

    def _predict(
        self, requests: Sequence[ForecastRequest]
    ) -> Sequence[Sequence[Quantiles] | SeriesFailure]:
        # Imported here because it is heavy, and outside the try: a missing library is not the
        # problem of one series.
        library = importlib.import_module("statsforecast.models")
        answers: list[Sequence[Quantiles] | SeriesFailure] = []
        for request in requests:
            try:
                answers.append(self._one(library, request))
            except _CannotForecast as error:
                answers.append(SeriesFailure(str(error)))
            except Exception as error:  # the library raises many types, also plain Exception
                answers.append(SeriesFailure(f"{type(error).__name__}: {error}"))
        return answers

    @abstractmethod
    def _one(self, library: Any, request: ForecastRequest) -> list[Quantiles]: ...


def _observed_weeks(request: ForecastRequest) -> tuple[list[int], Array]:
    """The positions of the weeks that are not masked, and their demand."""
    found = [(i, float(v)) for i, v in enumerate(request.series.demand) if v is not None]
    return [i for i, _ in found], np.array([v for _, v in found], dtype=np.float64)


def _quantiles(low: Array, median: Array, high: Array) -> list[Quantiles]:
    values = np.column_stack([low, median, high])
    if not np.isfinite(values).all():
        raise _CannotForecast("the model gave a value that is not a finite number")
    return [Quantiles(*(max(0.0, float(v)) for v in row)) for row in values]


def _interval_forecast(
    model: Any, y: Array, horizon: int, levels: QuantileLevels, **covariates: Array
) -> tuple[Array, Array, Array]:
    """Low, median and high from the library's own intervals.

    An interval of 80% goes from the 10% to the 90% quantile, so each side asks for its own one.
    """
    low = 100 * (1 - 2 * levels.low)
    high = 100 * (2 * levels.high - 1)
    result = model.forecast(y=y, h=horizon, level=sorted({low, high}), **covariates)
    return result[f"lo-{low}"], result["mean"], result[f"hi-{high}"]


# --- regular demand --------------------------------------------------------------------------


class IntervalModel(_StatsForecastModel):
    """A model with its own intervals, fitted on the observed weeks."""

    @abstractmethod
    def _model(self, library: Any) -> Any: ...

    def _one(self, library: Any, request: ForecastRequest) -> list[Quantiles]:
        weeks, y = _observed_weeks(request)
        masked_at_end = len(request.series.demand) - 1 - weeks[-1]
        covariates: dict[str, Array] = {}
        if request.covariates:
            table = np.array([(*c.past, *c.future) for c in request.covariates], dtype=np.float64).T
            past, future = table[weeks], table[weeks[-1] + 1 :]
            # The effect of something that never changed in the observed weeks cannot be learned.
            varies = np.ptp(past, axis=0) > 0
            if varies.any():
                covariates = {"X": past[:, varies], "X_future": future[:, varies]}
        horizon = masked_at_end + request.horizon_weeks
        parts = _interval_forecast(self._model(library), y, horizon, request.levels, **covariates)
        return _quantiles(*(part[masked_at_end:] for part in parts))


@registry.register
class Naive(IntervalModel):
    """The last observed week, with a range that grows every week (random walk)."""

    name = "naive"
    min_observed_weeks = 3

    def _model(self, library: Any) -> Any:
        return library.Naive()


@registry.register
class AutoETS(IntervalModel):
    """Exponential smoothing, with the error and trend type chosen by AICc. No seasons."""

    name = "auto_ets"
    min_observed_weeks = 8  # the library refuses fewer than 7

    def _model(self, library: Any) -> Any:
        return library.AutoETS(season_length=1)


@registry.register
class AutoARIMA(IntervalModel):
    """ARIMA with the order chosen by AICc. No seasons.

    Takes covariates. One that has the same value in all observed weeks is left out, because its
    effect is unknown. Covariates that repeat each other fail the series.
    """

    name = "auto_arima"
    supports_covariates = True
    min_observed_weeks = 8  # with 3 the library gives an infinite range

    def _model(self, library: Any) -> Any:
        return library.AutoARIMA(season_length=1)


@registry.register
class SeasonalNaive(_StatsForecastModel):
    """The same week of the last year in which it was observed."""

    name = "seasonal_naive"
    min_observed_weeks = SEASON + 2  # two yearly changes, to estimate the range

    def _one(self, library: Any, request: ForecastRequest) -> list[Quantiles]:
        demand = request.series.demand
        filled = np.array([math.nan if v is None else float(v) for v in demand], dtype=np.float64)
        changes = 0  # observed weeks that can be compared with a year before
        for week in range(SEASON, len(demand)):
            if demand[week] is None:
                filled[week] = filled[week - SEASON]
            elif not math.isnan(filled[week - SEASON]):
                changes += 1
        needed = [len(demand) - SEASON + step % SEASON for step in range(request.horizon_weeks)]
        if np.isnan(filled[needed]).any():
            raise _CannotForecast("a week to forecast was a stockout week in every past year")
        if changes < 2:
            raise _CannotForecast(f"{changes} week(s) can be compared with a year before, needs 2")
        low, median, high = _interval_forecast(
            library.SeasonalNaive(season_length=SEASON),
            filled,
            request.horizon_weeks,
            request.levels,
        )
        # The library divides the squared changes by the number of weeks after the first year. A
        # masked week adds no change, so without this the range would be too narrow.
        scale = math.sqrt((len(demand) - SEASON) / changes)
        return _quantiles(median - scale * (median - low), median, median + scale * (high - median))


# --- intermittent demand ---------------------------------------------------------------------


class _IntermittentModel(_StatsForecastModel):
    """A covariate-free model that forecasts one demand rate for all weeks.

    `error_weeks` is how many of the last observed weeks the errors are taken from, so that a range
    follows a change in the demand.
    """

    min_observed_weeks: ClassVar[int] = 2 * _WARM_UP

    def __init__(self, error_weeks: int = SEASON) -> None:
        if isinstance(error_weeks, bool) or not isinstance(error_weeks, int) or error_weeks < 1:
            raise ValueError("error_weeks must be a whole number of at least 1")
        self.error_weeks = error_weeks

    @property
    def parameters(self) -> Mapping[str, Parameter]:
        return {"error_weeks": self.error_weeks}

    @abstractmethod
    def _model(self, library: Any) -> Any: ...

    def _one(self, library: Any, request: ForecastRequest) -> list[Quantiles]:
        model = self._model(library)
        _, y = _observed_weeks(request)

        def rate(history: Array) -> float:
            return float(model.forecast(y=history, h=1)["mean"][0])

        horizon = request.horizon_weeks
        errors = [
            y[cut : cut + horizon] - rate(y[:cut])
            for cut in range(max(_WARM_UP, len(y) - self.error_weeks), len(y))
        ]
        levels = [request.levels.low, 0.5, request.levels.high]
        week = rate(y) + np.quantile(np.concatenate(errors), levels)
        return _quantiles(*(np.full(horizon, value) for value in week))


@registry.register
class Croston(_IntermittentModel):
    """Croston's method: the smoothed demand size divided by the smoothed time between demands."""

    name = "croston"

    def _model(self, library: Any) -> Any:
        return library.CrostonClassic()


@registry.register
class ADIDA(_IntermittentModel):
    """Demand summed over blocks as long as the mean time between demands, then smoothed."""

    name = "adida"

    def _model(self, library: Any) -> Any:
        return library.ADIDA()


@registry.register
class IMAPA(_IntermittentModel):
    """The mean of the ADIDA idea over every block length up to the mean time between demands."""

    name = "imapa"

    def _model(self, library: Any) -> Any:
        return library.IMAPA()


@registry.register
class TSB(_IntermittentModel):
    """Teunter-Syntetos-Babai: demand size times the chance of demand, both smoothed.

    The chance falls in every week without sales, so an item that stops selling goes to zero, which
    Croston's method does not do.
    """

    name = "tsb"

    def __init__(
        self, alpha_d: float = 0.2, alpha_p: float = 0.2, error_weeks: int = SEASON
    ) -> None:
        super().__init__(error_weeks)
        if not (0 < alpha_d <= 1 and 0 < alpha_p <= 1):
            raise ValueError("alpha_d and alpha_p must be above 0 and at most 1")
        self.alpha_d = alpha_d
        self.alpha_p = alpha_p

    @property
    def parameters(self) -> Mapping[str, Parameter]:
        return {**super().parameters, "alpha_d": self.alpha_d, "alpha_p": self.alpha_p}

    def _model(self, library: Any) -> Any:
        return library.TSB(alpha_d=self.alpha_d, alpha_p=self.alpha_p)
