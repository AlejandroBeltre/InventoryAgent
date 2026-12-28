"""The forecaster interface, its request and its result.

Callers use `Forecaster.forecast`; a model implements `_predict`. The base class checks everything
that must hold for any model, so an adapter cannot forget it:

* A series that is INSUFFICIENT_DATA, or has fewer observed weeks than the model needs, gets an
  INSUFFICIENT_DATA result. This is only what the model needs to compute at all. Whether a SKU has
  enough history to be useful is decided by the calibration tiers.
* An INCONSISTENT series (its stock history contradicts itself) is forecast like any other: its
  recorded stockouts are masked, but stockouts that only the counts show are not. The model does not
  judge this. The caller must run the calibration tier gate first, which decides whether such a
  series is forecast and shows the warning.
* Covariates given to a model that cannot take them raise UnsupportedCovariatesError.
* A model reports a series that it could not forecast as a SeriesFailure, which becomes a FAILED
  result with its message. An exception is not caught here: it fails the whole batch, loudly.
* Quantiles must be finite, not negative and in order. Anything else raises ModelContractError;
  nothing is corrected. A model whose intervals can go below zero states in its documentation how
  it handles that.

Quantiles leave the model as floats and are rounded once, here, to the 3 decimals of a quantity.
From then on they are exact decimals, so the reorder policy never computes with floats.

A forecast starts in the week after the series. That can be before the data cutoff, when the client
has not sent the latest sales (see `engine.weekly`). The horizon of the request must then cover the
missing weeks too, and `ForecastResult.missing_weeks` says how many of the periods they are.

The quantiles are per week. The high quantile of a total over several weeks is not the sum of the
weekly high quantiles: that sum overstates it unless the weeks move together.
"""

from __future__ import annotations

import math
import platform
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from functools import cache
from importlib import metadata
from typing import ClassVar, final

from engine import __version__
from engine.forecasting.quantiles import QuantileLevels
from engine.stockouts import SeriesKey, Status
from engine.weekly import WeeklySeries, first_open_week

_QUANTUM = Decimal("0.001")

Parameter = str | int | float | bool | None


class UnsupportedCovariatesError(ValueError):
    """Covariates were passed to a model that cannot use them."""


class ModelContractError(RuntimeError):
    """A model returned something that is not a valid forecast."""


class ForecastStatus(StrEnum):
    OK = "OK"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    FAILED = "FAILED"  # the model could not forecast this series


@dataclass(frozen=True)
class Covariate:
    """An outside signal: one value per week of history, then one per week forecast."""

    name: str
    past: tuple[float, ...]
    future: tuple[float, ...]
    # Covariates of one group are tried and kept together (engine.backtest).
    group: str = ""
    # False for a signal that nobody knows in advance, such as a price: `future` is then a guess,
    # and a backtest may not use the values that came later.
    known_ahead: bool = True

    def __post_init__(self) -> None:
        if not all(math.isfinite(value) for value in (*self.past, *self.future)):
            raise ValueError(f"covariate {self.name!r} has a value that is not a finite number")


@dataclass(frozen=True)
class ForecastRequest:
    series: WeeklySeries
    horizon_weeks: int
    levels: QuantileLevels = QuantileLevels()
    covariates: tuple[Covariate, ...] = ()

    def __post_init__(self) -> None:
        if self.horizon_weeks < 1:
            raise ValueError("horizon_weeks must be at least 1")
        names = [c.name for c in self.covariates]
        if len(set(names)) != len(names):
            raise ValueError("two covariates have the same name")
        for c in self.covariates:
            if (len(c.past), len(c.future)) != (len(self.series.weeks), self.horizon_weeks):
                raise ValueError(f"covariate {c.name!r} does not match the history and horizon")


@dataclass(frozen=True)
class Quantiles:
    """What a model returns for one week, in stock units."""

    low: float
    median: float
    high: float


@dataclass(frozen=True)
class SeriesFailure:
    """What a model returns for a series that it could not forecast."""

    message: str


@dataclass(frozen=True)
class PeriodForecast:
    week_start: date  # a Monday
    low: Decimal
    median: Decimal
    high: Decimal


@dataclass(frozen=True)
class ForecastResult:
    """The outcome for one series. `periods` is empty unless the status is OK."""

    key: SeriesKey
    status: ForecastStatus
    model: str
    parameters: Mapping[str, Parameter]
    library_versions: Mapping[str, str]  # Python, the engine and `Forecaster.libraries`
    data_cutoff: date
    levels: QuantileLevels
    periods: tuple[PeriodForecast, ...] = ()
    message: str = ""  # why the status is not OK; for logs, not for the interface

    @property
    def missing_weeks(self) -> int:
        """How many of the first periods are over at the cutoff: weeks without imported sales.

        The periods after them are the weeks to plan for.
        """
        upcoming = first_open_week(self.data_cutoff)
        return sum(period.week_start < upcoming for period in self.periods)


@cache
def _library_versions(libraries: tuple[str, ...]) -> dict[str, str]:
    """Raises PackageNotFoundError for a library that is not installed."""
    own = {"python": platform.python_version(), "inventory-engine": __version__}
    return own | {name: metadata.version(name) for name in libraries}


class Forecaster(ABC):
    """A forecasting model. Same requests, same parameters, same results."""

    name: ClassVar[str]  # stored with every forecast: never reuse one for another method
    supports_covariates: ClassVar[bool] = False
    min_observed_weeks: ClassVar[int] = 1
    # False: the other series in a call can move a quantile by its last digits (see the model's
    # documentation). Only a call with the same requests in the same order repeats exactly.
    batch_invariant: ClassVar[bool] = True
    # True: the model has terms for the time of the year. It may forecast only items of the SEASONAL
    # tier (FR-C5); `engine.selection` holds that gate.
    seasonal: ClassVar[bool] = False
    # The distributions (names as in pip) whose version can change the numbers, also those that
    # the model's own library uses. Their installed versions are stored with every forecast.
    libraries: ClassVar[tuple[str, ...]] = ()

    @property
    def parameters(self) -> Mapping[str, Parameter]:
        """Everything besides the data that changes the output; stored with every forecast."""
        return {}

    @abstractmethod
    def _predict(
        self, requests: Sequence[ForecastRequest]
    ) -> Sequence[Sequence[Quantiles] | SeriesFailure]:
        """One answer per request, in order, each with one Quantiles per week of its horizon.

        Called with at least one request. Every series has `min_observed_weeks` or more weeks with a
        value; stockout weeks are None in `series.demand` and must not be read as zero.
        """

    @final
    def forecast(self, requests: Sequence[ForecastRequest]) -> tuple[ForecastResult, ...]:
        """One result per request, in order."""
        if not self.supports_covariates and any(r.covariates for r in requests):
            raise UnsupportedCovariatesError(f"model {self.name!r} takes no covariates")
        results: dict[int, ForecastResult] = {}
        ready: list[int] = []
        for index, request in enumerate(requests):
            series = request.series
            observed = sum(value is not None for value in series.demand)
            insufficient = series.status is Status.INSUFFICIENT_DATA
            if insufficient or observed < self.min_observed_weeks:
                message = f"{observed} observed week(s), the model needs {self.min_observed_weeks}"
                if insufficient:
                    message = "; ".join(e.message for e in series.errors) or "not enough data"
                status = ForecastStatus.INSUFFICIENT_DATA
                results[index] = self._result(request, status, message=message)
            else:
                ready.append(index)
        if ready:
            answers = self._predict([requests[index] for index in ready])
            if len(answers) != len(ready):
                raise ModelContractError(
                    f"model {self.name!r} gave {len(answers)} answers to {len(ready)} requests"
                )
            for index, answer in zip(ready, answers, strict=True):
                results[index] = self._from_answer(requests[index], answer)
        return tuple(results[index] for index in range(len(requests)))

    @final
    def failed(self, request: ForecastRequest, message: str) -> ForecastResult:
        """The FAILED result of a request whose `forecast` call raised, for a caller that goes on
        with its other series."""
        return self._result(request, ForecastStatus.FAILED, message=message)

    def _result(
        self,
        request: ForecastRequest,
        status: ForecastStatus,
        *,
        periods: tuple[PeriodForecast, ...] = (),
        message: str = "",
    ) -> ForecastResult:
        return ForecastResult(
            key=request.series.key,
            status=status,
            model=self.name,
            parameters=dict(self.parameters),
            library_versions=dict(_library_versions(self.libraries)),
            data_cutoff=request.series.as_of,
            levels=request.levels,
            periods=periods,
            message=message,
        )

    def _from_answer(
        self, request: ForecastRequest, answer: Sequence[Quantiles] | SeriesFailure
    ) -> ForecastResult:
        if isinstance(answer, SeriesFailure):
            return self._result(request, ForecastStatus.FAILED, message=answer.message)
        where = f"model {self.name!r}, {request.series.key}"
        if len(answer) != request.horizon_weeks:
            raise ModelContractError(
                f"{where}: {len(answer)} weeks instead of {request.horizon_weeks}"
            )
        monday = request.series.weeks[-1].week_start
        periods: list[PeriodForecast] = []
        for q in answer:
            values = (q.low, q.median, q.high)
            if not all(math.isfinite(v) for v in values) or not 0 <= q.low <= q.median <= q.high:
                raise ModelContractError(f"{where}: invalid quantiles {values}")
            monday += timedelta(days=7)
            low, median, high = (Decimal(float(v)).quantize(_QUANTUM) for v in values)
            periods.append(PeriodForecast(monday, low, median, high))
        return self._result(request, ForecastStatus.OK, periods=tuple(periods))
