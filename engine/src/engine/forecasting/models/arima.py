"""ARIMA(0,1,1) with regressors: the model that tries covariates on every item.

Without covariates this is simple exponential smoothing: a level that moves a little every week.
With them, the effect of each covariate is estimated by regression, and the smoothing follows what
is left of the demand.

`auto_arima` takes covariates too, but it searches for its order. That makes it slow, and with
covariates the rounding of the processor can decide which order wins, so a forecast could not be
made again on another machine. Here the order is fixed, so neither happens. Stockout weeks and
quantiles are handled as in every regular model of `statsforecast_models`.
"""

from __future__ import annotations

from typing import Any

from engine.forecasting.models.statsforecast_models import IntervalModel
from engine.forecasting.registry import registry


@registry.register
class ARIMA011(IntervalModel):
    """Takes covariates. One that has the same value in all observed weeks is left out, because its
    effect is unknown. Covariates that repeat each other fail the series."""

    name = "arima_011"
    supports_covariates = True
    min_observed_weeks = 8

    def _model(self, library: Any) -> Any:
        return library.ARIMA(order=(0, 1, 1), season_length=1)
