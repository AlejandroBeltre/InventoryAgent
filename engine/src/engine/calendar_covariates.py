"""Weekly covariates from the holiday calendar of a country (FR-C4).

    holidays             public holidays in the week
    holidays_next_week   public holidays in the week after, because people buy ahead of them
    month_end            1 if the last day of a month is in the week, else 0

The holidays come from the `holidays` package, which works offline. Only nationwide public holidays
count, on the day they are observed. The values are what the installed release says: a stored
forecast keeps the ones it was made with.

The calendar is known in advance, so its past and future values are equally exact and a backtest
with them is fair.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, timedelta
from functools import cache

import holidays

from engine.forecasting import Covariate
from engine.weekly import WeeklySeries

_DAY = timedelta(days=1)
_WEEK = timedelta(days=7)


class UnknownCountryError(ValueError):
    """There is no holiday calendar for this country."""


@cache
def supported_countries() -> frozenset[str]:
    """The ISO 3166-1 alpha-2 codes that have a calendar."""
    return frozenset(holidays.list_supported_countries(include_aliases=False))


@cache
def _public_holidays(country: str, year: int) -> frozenset[date]:
    return frozenset(holidays.country_holidays(country, years=year))


def public_holidays(country: str, first: date, last: date) -> frozenset[date]:
    """The public holidays from `first` to `last`, both included."""
    if country not in supported_countries():
        raise UnknownCountryError(f"no holiday calendar for country {country!r}")
    days = (d for y in range(first.year, last.year + 1) for d in _public_holidays(country, y))
    return frozenset(day for day in days if first <= day <= last)


def calendar_covariates(
    country: str, series: WeeklySeries, horizon_weeks: int
) -> tuple[Covariate, ...]:
    """The covariates for the weeks of `series` and the `horizon_weeks` after its last one."""
    if not series.weeks:
        return ()
    count = len(series.weeks)
    first = series.weeks[0].week_start
    mondays = [first + i * _WEEK for i in range(count + horizon_weeks + 1)]  # one to look ahead
    free = public_holidays(country, first, mondays[-1] + 6 * _DAY)
    per_week = [_days_in(monday, free) for monday in mondays]
    values = {
        "holidays": per_week[:-1],
        "holidays_next_week": per_week[1:],
        "month_end": [
            float(any((monday + (i + 1) * _DAY).day == 1 for i in range(7)))
            for monday in mondays[:-1]
        ],
    }
    return tuple(
        Covariate(k, tuple(v[:count]), tuple(v[count:]), group="calendar")
        for k, v in values.items()
    )


def _days_in(monday: date, days: Collection[date]) -> float:
    return float(sum(monday + i * _DAY in days for i in range(7)))
