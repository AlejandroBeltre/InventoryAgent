"""What a model saw and answered, as plain JSON, so a stored forecast can be made again (FR-C6).

The records behind a forecast can change later: a late sale is imported, a wrong count is
corrected. The cutoff alone then no longer leads to the same numbers, so the weekly series and the
covariates are stored with the forecast.

`dump_inputs` writes only what the forecast does not already say elsewhere. The key, the cutoff, the
horizon and the quantile levels are given back to `load_request`. `dump_result` writes the answer.
Quantities are written as strings and stay exact.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from engine.forecasting.base import Covariate, ForecastRequest, ForecastResult, PeriodForecast
from engine.forecasting.quantiles import QuantileLevels
from engine.stockouts import Issue, IssueCode, SeriesKey, Status
from engine.weekly import WeekBucket, WeeklySeries, WeekState

FORMAT = 1  # raise it when the layout changes; stored forecasts keep the one they have
_WEEK = timedelta(days=7)
_LETTERS = {WeekState.OBSERVED: "O", WeekState.STOCKOUT: "S", WeekState.UNVERIFIED: "U"}
_STATES = {letter: state for state, letter in _LETTERS.items()}


def _dump_issues(issues: Sequence[Issue]) -> list[dict[str, Any]]:
    return [
        {"code": i.code.value, "message": i.message, "on": i.on.isoformat() if i.on else None}
        for i in issues
    ]


def _load_issues(rows: Sequence[Mapping[str, Any]]) -> tuple[Issue, ...]:
    return tuple(
        Issue(
            IssueCode(row["code"]),
            row["message"],
            date.fromisoformat(row["on"]) if row["on"] else None,
        )
        for row in rows
    )


def dump_inputs(request: ForecastRequest) -> dict[str, Any]:
    series = request.series
    first = series.weeks[0].week_start if series.weeks else None
    if first and any(w.week_start != first + i * _WEEK for i, w in enumerate(series.weeks)):
        raise ValueError(f"the weeks of {series.key} are not consecutive")
    return {
        "format": FORMAT,
        "status": series.status.value,
        "stock_status": series.stock_status.value,
        "first_week": first.isoformat() if first else None,
        "sold": [str(w.sold) for w in series.weeks],
        "states": "".join(_LETTERS[w.state] for w in series.weeks),  # one letter per week
        "errors": _dump_issues(series.errors),
        "warnings": _dump_issues(series.warnings),
        "covariates": [
            {
                "name": c.name,
                "past": list(c.past),
                "future": list(c.future),
                "group": c.group,
                "known_ahead": c.known_ahead,
            }
            for c in request.covariates
        ],
    }


def load_request(
    inputs: Mapping[str, Any],
    *,
    key: SeriesKey,
    data_cutoff: date,
    horizon_weeks: int,
    levels: QuantileLevels,
) -> ForecastRequest:
    """The request that `dump_inputs` was given."""
    if inputs["format"] != FORMAT:
        raise ValueError(f"unknown format of stored forecast inputs: {inputs['format']!r}")
    first = date.fromisoformat(inputs["first_week"]) if inputs["first_week"] else data_cutoff
    weeks = tuple(
        WeekBucket(first + i * _WEEK, Decimal(sold), _STATES[letter])
        for i, (sold, letter) in enumerate(zip(inputs["sold"], inputs["states"], strict=True))
    )
    series = WeeklySeries(
        key=key,
        status=Status(inputs["status"]),
        stock_status=Status(inputs["stock_status"]),
        as_of=data_cutoff,
        weeks=weeks,
        errors=_load_issues(inputs["errors"]),
        warnings=_load_issues(inputs["warnings"]),
    )
    covariates = tuple(
        # A JSON database can give 1e22 back as a whole number.
        Covariate(
            c["name"],
            tuple(map(float, c["past"])),
            tuple(map(float, c["future"])),
            c.get("group", ""),  # not in the first ones that were stored
            c.get("known_ahead", True),
        )
        for c in inputs["covariates"]
    )
    return ForecastRequest(series, horizon_weeks, levels, covariates)


def dump_result(result: ForecastResult) -> dict[str, Any]:
    """How the numbers were made and the numbers."""
    return {
        "status": result.status.value,
        "message": result.message,
        "model_name": result.model,
        "parameters": dict(result.parameters),
        "library_versions": dict(result.library_versions),
        "low_level": result.levels.low,
        "high_level": result.levels.high,
        "periods": [
            {
                "week_start": period.week_start.isoformat(),
                "low": str(period.low),
                "median": str(period.median),
                "high": str(period.high),
            }
            for period in result.periods
        ],
    }


def load_periods(rows: Sequence[Mapping[str, str]]) -> tuple[PeriodForecast, ...]:
    """The `periods` that `dump_result` wrote."""
    return tuple(
        PeriodForecast(
            date.fromisoformat(row["week_start"]),
            Decimal(row["low"]),
            Decimal(row["median"]),
            Decimal(row["high"]),
        )
        for row in rows
    )
