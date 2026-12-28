"""A weekly covariate from daily exchange rates (FR-C4).

The value of a week is the last rate published up to its Sunday, so a week without a rate has the
one of the week before. It is written as an index: 100 is the first week of the history, so 105
means 5% above it.

Nobody knows a rate in advance. For weeks after the last known rate the covariate repeats it, and it
is marked `known_ahead=False`, so that a backtest does the same at every past date and never sees a
rate that came later.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping
from datetime import date, timedelta

from engine.forecasting import Covariate
from engine.weekly import WeeklySeries

_WEEK = timedelta(days=7)
_SUNDAY = timedelta(days=6)


def rate_covariate(
    name: str, rates: Mapping[date, float], series: WeeklySeries, horizon_weeks: int
) -> Covariate | None:
    """The covariate for the weeks of `series` and the `horizon_weeks` after its last one.

    `rates` are the daily rates known on the day of the forecast. None if there was no rate yet in
    the first week of the history: nothing is made up for it.
    """
    if not series.weeks:
        return None
    days = sorted(rates)
    sunday = series.weeks[0].week_start + _SUNDAY
    if not days or days[0] > sunday:
        return None
    count = len(series.weeks)
    values = [
        rates[days[bisect_right(days, sunday + i * _WEEK) - 1]]
        for i in range(count + horizon_weeks)
    ]
    index = [100 * value / values[0] for value in values]
    return Covariate(
        name, tuple(index[:count]), tuple(index[count:]), group="exchange_rate", known_ahead=False
    )
