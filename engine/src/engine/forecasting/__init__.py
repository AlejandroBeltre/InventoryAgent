"""One interface for every forecasting model (FR-C1, FR-C2).

To add a model, put one module in `engine/forecasting/models/` with a `Forecaster` subclass that is
decorated with `@registry.register`. Nothing else changes: the module is found by itself, and the
contract tests (`engine/tests/test_forecaster_contract.py`) run on every registered model.
"""

from engine.forecasting.base import (
    Covariate,
    Forecaster,
    ForecastRequest,
    ForecastResult,
    ForecastStatus,
    ModelContractError,
    Parameter,
    PeriodForecast,
    Quantiles,
    SeriesFailure,
    UnsupportedCovariatesError,
)
from engine.forecasting.quantiles import QuantileLevels
from engine.forecasting.registry import ForecasterRegistry, UnknownModelError, registry
from engine.forecasting.snapshot import dump_inputs, dump_result, load_periods, load_request

__all__ = [
    "Covariate",
    "ForecastRequest",
    "ForecastResult",
    "ForecastStatus",
    "Forecaster",
    "ForecasterRegistry",
    "ModelContractError",
    "Parameter",
    "PeriodForecast",
    "QuantileLevels",
    "Quantiles",
    "SeriesFailure",
    "UnknownModelError",
    "UnsupportedCovariatesError",
    "dump_inputs",
    "dump_result",
    "load_periods",
    "load_request",
    "registry",
]
