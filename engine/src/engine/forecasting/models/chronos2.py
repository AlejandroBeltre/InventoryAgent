"""Chronos-2 zero-shot on CPU: a pretrained model that forecasts without being fitted to the client.

Nothing here falls back to another model. A missing library or missing weights raise
Chronos2UnavailableError, an error while computing fails the whole batch, and a series whose answer
is not a finite number becomes a FAILED result.

* Installation. The library is the optional extra `inventory-engine[chronos]`. The weights are
  pinned to one revision and must already be in the Hugging Face cache: a forecast never downloads
  anything. The README has both commands.
* Loading. The weights are loaded on first use, once per process, and then shared by every instance.
  Celery starts its processes with fork, so do not load them before the workers have started.
* Stockout weeks are passed as missing values, which the model accepts.
* Quantiles. The model gives a fixed set of levels between 1% and 99%. A level in between is
  interpolated; one outside is refused, because the model knows nothing about it. The model predicts
  each level separately, so neighbouring levels can cross: they are put in ascending order, the
  usual rearrangement of quantiles. Demand cannot be negative, so quantiles below zero are set to
  zero. All of that is part of the method.
* Batches. Series that share a horizon and the names of their covariates are computed together. The
  model computes with 32-bit numbers, so the same series can come out differently in its last
  digits when the rest of the batch, or the processor, is another: a few parts in a million, which
  can move a quantile by 0.001. The same batch on the same machine repeats exactly.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Any, Protocol

from engine.forecasting.base import (
    Forecaster,
    ForecastRequest,
    Parameter,
    Quantiles,
    SeriesFailure,
)
from engine.forecasting.registry import registry

WEIGHTS_REPOSITORY = "amazon/chronos-2"
WEIGHTS_REVISION = "29ec3766d36d6f73f0696f85560a422f50e8498c"  # Apache-2.0
MAX_HORIZON_WEEKS = 1024  # the longest that the model was made for
BATCH_ROWS = 256  # series computed at once; every covariate counts as one more


class Chronos2UnavailableError(RuntimeError):
    """The library or the weights are not installed on this machine."""


@dataclass(frozen=True)
class ModelInput:
    demand: Sequence[float]  # NaN where the demand is unknown
    past: Mapping[str, Sequence[float]]
    future: Mapping[str, Sequence[float]]


class Pipeline(Protocol):
    """The loaded model, without the types of its library."""

    @property
    def levels(self) -> Sequence[float]:
        """The quantile levels of the model, ascending."""

    def predict(self, inputs: Sequence[ModelInput], horizon: int) -> list[list[list[float]]]:
        """Per input, per week, one value for each of `levels`."""


class _LibraryPipeline:
    def __init__(self, revision: str) -> None:
        try:
            from chronos import Chronos2Pipeline
            from huggingface_hub import snapshot_download
        except ImportError as exc:
            raise Chronos2UnavailableError(
                "Chronos-2 needs the optional extra: inventory-engine[chronos]"
            ) from exc
        try:
            # Resolved first: given the name of the repository, the library would ask the network.
            path = snapshot_download(WEIGHTS_REPOSITORY, revision=revision, local_files_only=True)
            self._pipeline: Any = Chronos2Pipeline.from_pretrained(path, local_files_only=True)
        except OSError as exc:
            raise Chronos2UnavailableError(
                f"the weights {WEIGHTS_REPOSITORY} at revision {revision} are not on this machine"
            ) from exc
        self.levels: Sequence[float] = tuple(float(level) for level in self._pipeline.quantiles)

    def predict(self, inputs: Sequence[ModelInput], horizon: int) -> list[list[list[float]]]:
        import numpy as np

        def arrays(values: Mapping[str, Sequence[float]]) -> dict[str, Any]:
            return {name: np.asarray(v, dtype=np.float32) for name, v in values.items()}

        answers = self._pipeline.predict(
            [
                {
                    "target": np.asarray(i.demand, dtype=np.float32),
                    "past_covariates": arrays(i.past),
                    "future_covariates": arrays(i.future),
                }
                for i in inputs
            ],
            prediction_length=horizon,
            batch_size=BATCH_ROWS,
            limit_prediction_length=True,
        )
        # Each answer is (1 target, levels, weeks).
        return [answer[0].T.tolist() for answer in answers]


_loaded: dict[str, Pipeline] = {}
_loading = Lock()


def load_pipeline(revision: str) -> Pipeline:
    """The model, loaded once per process. A failed load is not remembered."""
    with _loading:
        if revision not in _loaded:
            _loaded[revision] = _LibraryPipeline(revision)
        return _loaded[revision]


@registry.register
class Chronos2(Forecaster):
    name = "chronos2"
    supports_covariates = True
    batch_invariant = False
    # The packages behind the numbers; their versions are stored with every forecast (S3-06).
    libraries = ("chronos-forecasting", "torch", "transformers", "numpy", "huggingface-hub")

    def __init__(self, revision: str = WEIGHTS_REVISION) -> None:
        self._revision = revision

    @property
    def parameters(self) -> Mapping[str, Parameter]:
        return {"revision": self._revision}

    def _predict(
        self, requests: Sequence[ForecastRequest]
    ) -> Sequence[Sequence[Quantiles] | SeriesFailure]:
        longest = max(request.horizon_weeks for request in requests)
        if longest > MAX_HORIZON_WEEKS:
            raise ValueError(
                f"Chronos-2 forecasts {MAX_HORIZON_WEEKS} weeks at most, not {longest}"
            )
        pipeline = load_pipeline(self._revision)
        lowest, highest = pipeline.levels[0], pipeline.levels[-1]
        for levels in (request.levels for request in requests):
            if levels.low < lowest or levels.high > highest:
                raise ValueError(f"Chronos-2 has no quantiles outside {lowest} to {highest}")

        # The library takes one horizon and one set of covariates per call.
        groups: dict[tuple[int, tuple[str, ...]], list[int]] = {}
        for index, request in enumerate(requests):
            names = tuple(sorted(c.name for c in request.covariates))
            groups.setdefault((request.horizon_weeks, names), []).append(index)

        answers: dict[int, list[Quantiles] | SeriesFailure] = {}
        for (horizon, _), indexes in groups.items():
            weeks = pipeline.predict([_model_input(requests[i]) for i in indexes], horizon)
            for index, answer in zip(indexes, weeks, strict=True):
                answers[index] = _quantiles(requests[index], pipeline.levels, answer)
        return [answers[index] for index in range(len(requests))]


def _model_input(request: ForecastRequest) -> ModelInput:
    covariates = sorted(request.covariates, key=lambda c: c.name)
    return ModelInput(
        demand=[math.nan if v is None else float(v) for v in request.series.demand],
        past={c.name: c.past for c in covariates},
        future={c.name: c.future for c in covariates},
    )


def _quantiles(
    request: ForecastRequest, levels: Sequence[float], weeks: Sequence[Sequence[float]]
) -> list[Quantiles] | SeriesFailure:
    result = []
    for week in weeks:
        if not all(math.isfinite(value) for value in week):
            return SeriesFailure("Chronos-2 returned a value that is not a finite number")
        values = [max(0.0, value) for value in sorted(week)]
        low, median, high = (
            _interpolate(level, levels, values)
            for level in (request.levels.low, 0.5, request.levels.high)
        )
        result.append(Quantiles(low, median, high))
    return result


def _interpolate(level: float, levels: Sequence[float], values: Sequence[float]) -> float:
    right = bisect_left(levels, level)
    if levels[right] == level:
        return values[right]
    left = right - 1
    share = (level - levels[left]) / (levels[right] - levels[left])
    # Kept between its neighbours, which rounding could otherwise leave by the last digit.
    return min(values[left] + share * (values[right] - values[left]), values[right])
