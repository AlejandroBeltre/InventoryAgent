"""The quantile levels that a forecast is asked for."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QuantileLevels:
    """The low and high levels of a forecast; the middle one is always the median.

    The defaults are a central 80% range. The reorder policy can ask for another high level, such
    as the service level of the item.
    """

    low: float = 0.1
    high: float = 0.9

    def __post_init__(self) -> None:
        if not 0 < self.low < 0.5 < self.high < 1:
            raise ValueError("quantile levels must satisfy 0 < low < 0.5 < high < 1")
