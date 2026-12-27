"""The naive baseline: next week sells what the last observed week sold.

It is the yardstick for the backtests, written without any library so that it cannot change with
one. The range comes from the usual random walk: the variance grows by the same amount every week.
That amount is estimated from the changes between observed weeks. A change across a masked gap of k
weeks counts as k weeks of variance, and weeks masked at the end of the history widen the forecast.

Demand cannot be negative, so quantiles below zero are set to zero. That is part of the method.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise
from statistics import NormalDist

from engine.forecasting.base import Forecaster, ForecastRequest, Quantiles, SeriesFailure
from engine.forecasting.registry import registry


@registry.register
class NaiveBaseline(Forecaster):
    name = "naive_baseline"
    min_observed_weeks = 2  # one change, to estimate the range

    def _predict(
        self, requests: Sequence[ForecastRequest]
    ) -> Sequence[Sequence[Quantiles] | SeriesFailure]:
        return [self._one(request) for request in requests]

    def _one(self, request: ForecastRequest) -> list[Quantiles]:
        demand = request.series.demand
        observed = [(i, float(value)) for i, value in enumerate(demand) if value is not None]
        changes = [(b - a) ** 2 / (j - i) for (i, a), (j, b) in pairwise(observed)]
        weekly_variance = math.fsum(changes) / len(changes)
        last_index, last = observed[-1]
        z_low = NormalDist().inv_cdf(request.levels.low)
        z_high = NormalDist().inv_cdf(request.levels.high)
        result = []
        for step in range(request.horizon_weeks):
            sigma = math.sqrt(weekly_variance * (len(demand) + step - last_index))
            result.append(Quantiles(max(0.0, last + z_low * sigma), last, last + z_high * sigma))
        return result
