"""The pinned behaviour of the engine: how it is computed, compared and updated (FR-C6).

    python tests/goldens.py            show what changed
    python tests/goldens.py --update   accept it: rewrite the files in tests/golden

`golden/README.md` says when to accept a change and how the tolerance was chosen.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import cache, partial
from pathlib import Path
from typing import Any

from engine.backtest import BASELINE_MODEL, Accuracy, ModelBacktest, backtest
from engine.forecasting import Covariate, Forecaster, ForecastRequest, ForecastResult, registry
from engine.stockouts import SeriesKey, SkuStockHistory, StockCount
from engine.synthetic import Archetype, SeriesSpec, simulate
from engine.tiers import PurchaseEntry, TierResult, assign_tier
from engine.weekly import (
    PlanningHorizon,
    SaleEntry,
    SkuHistory,
    WeeklySeries,
    build_weekly_series,
)

FOLDER = Path(__file__).parent / "golden"
UPDATE_COMMAND = "python tests/goldens.py --update"

# Fractions are compared with this much room, everything else exactly. See golden/README.md.
RELATIVE_TOLERANCE = 1e-4
ABSOLUTE_TOLERANCE = 0.002

# Here the rounding of the processor decides which ARIMA order wins, and that moves the forecast by
# up to 25%. No tolerance can tell that from a real change, so it is not pinned.
UNSTABLE_WITH_COVARIATE = {("auto_arima", Archetype.SEASONAL)}

CHRONOS2 = "chronos2"  # needs its weights, so it has a file of its own
START = date(2024, 1, 1)  # a Monday
WEEKS = 112  # enough for the top tier, also when the first sale is some weeks late
REVIEW_DAYS = 7
SPECS = {
    Archetype.STEADY: SeriesSpec(
        Archetype.STEADY, 12, 14, Decimal(24), Decimal(12), inject_stockouts=True
    ),
    Archetype.INTERMITTENT: SeriesSpec(
        Archetype.INTERMITTENT, 0.3, 21, Decimal(6), Decimal(6), inject_stockouts=True
    ),
    Archetype.SEASONAL: SeriesSpec(
        Archetype.SEASONAL,
        8,
        10,
        Decimal(10),
        Decimal(5),
        fractional=True,
        peak_day_of_year=350,
        inject_stockouts=True,
    ),
}
# Weeks of records, and weeks without any after them. Together they pass through every tier.
YOUNG_WEEKS = 30  # a history as a new client has it
TIER_CUTOFFS = ((6, 0), (30, 0), (30, 6), (60, 0), (60, 6), (WEEKS, 0), (WEEKS, 6))


# --- the item ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    """The records of a synthetic item, with stock counted every Sunday."""

    history: SkuHistory
    purchases: tuple[PurchaseEntry, ...]
    horizon: PlanningHorizon

    def until(self, last: date) -> Item:
        """What was known at the end of a day."""
        stock = self.history.stock
        counts = [c for c in stock.counts if c.as_of_date <= last]
        sales = [s for s in self.history.sales if s.date <= last]
        purchases = tuple(
            PurchaseEntry(p.ordered, p.received if p.received and p.received <= last else None)
            for p in self.purchases
            if p.ordered <= last
        )
        return Item(SkuHistory(SkuStockHistory(stock.key, counts), sales), purchases, self.horizon)


def _sunday(weeks: int) -> date:
    return START + timedelta(days=7 * weeks - 1)


@cache
def synthetic_item(archetype: Archetype) -> Item:
    spec = SPECS[archetype]
    played = simulate(spec, start=START, days=7 * WEEKS, seed="golden")
    counts = [StockCount(played.day(i), played.on_hand[i]) for i in range(6, 7 * WEEKS, 7)]
    sales = [SaleEntry(played.day(i), sold) for i, sold in enumerate(played.sales) if sold]
    return Item(
        SkuHistory(SkuStockHistory(SeriesKey(archetype.value, "golden"), counts), sales),
        tuple(PurchaseEntry(p.ordered, p.received) for p in played.purchases),
        PlanningHorizon(spec.lead_time_days, REVIEW_DAYS),
    )


def request_for(
    archetype: Archetype, *, weeks: int = WEEKS, covariate: bool = False
) -> ForecastRequest:
    item = synthetic_item(archetype).until(_sunday(weeks))
    series = build_weekly_series(item.history, as_of=_sunday(weeks))
    horizon = item.horizon.weeks
    if not covariate:
        return ForecastRequest(series, horizon)
    first = series.weeks[0].week_start
    december = [
        float((first + timedelta(days=7 * week)).month == 12)
        for week in range(len(series.weeks) + horizon)
    ]
    past = len(series.weeks)
    signal = Covariate("december", tuple(december[:past]), tuple(december[past:]))
    return ForecastRequest(series, horizon, covariates=(signal,))


# --- what is pinned ----------------------------------------------------------------------------


def _series(series: WeeklySeries) -> dict[str, Any]:
    return {
        "status": series.status.value,
        "stock_status": series.stock_status.value,
        "errors": [issue.code.value for issue in series.errors],
        "warnings": [issue.code.value for issue in series.warnings],
        "weeks": {w.week_start.isoformat(): [str(w.sold), w.state.value] for w in series.weeks},
    }


def _tier(result: TierResult) -> dict[str, Any]:
    return {
        "tier": result.tier.name,
        "status": result.status.value,
        "reasons": [reason.value for reason in result.reasons],
        "needs": {need.code.value: [need.have, need.required] for need in result.needs},
        "demoted_from": None if result.demoted_from is None else result.demoted_from.name,
        "last_data_date": result.last_data_date.isoformat() if result.last_data_date else None,
    }


def _tiers(item: Item) -> dict[str, Any]:
    pinned = {}
    for weeks, silent in TIER_CUTOFFS:
        known = item.until(_sunday(weeks))
        series = build_weekly_series(known.history, as_of=_sunday(weeks + silent))
        result = assign_tier(
            known.history, series, purchases=known.purchases, horizon=known.horizon
        )
        pinned[f"{weeks} weeks of records, then {silent} without"] = _tier(result)
    return pinned


def _forecast(result: ForecastResult) -> dict[str, Any]:
    """Per week the low, median and high quantile."""
    return {
        "status": result.status.value,
        "parameters": dict(result.parameters),
        "weeks": {
            p.week_start.isoformat(): [float(p.low), float(p.median), float(p.high)]
            for p in result.periods
        },
    }


def _accuracy(accuracy: Accuracy | None) -> dict[str, Any] | None:
    if accuracy is None:
        return None
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in asdict(accuracy).items()}


def _model_backtest(model: ModelBacktest) -> dict[str, Any]:
    ratio = model.relative_pinball
    return {
        "status": model.status.value,
        "accuracy": _accuracy(model.accuracy),
        "relative_pinball": None if ratio is None else float(ratio),
        "missed": {m.cutoff.isoformat(): m.status.value for m in model.missed},
    }


def _models(request: ForecastRequest, models: Sequence[Forecaster]) -> dict[str, Any]:
    """The forecast of each model for today, and how well it would have forecast the past."""
    (result,) = backtest([request], [m for m in models if m.name != BASELINE_MODEL])
    return {
        "forecasts": {m.name: _forecast(m.forecast([request])[0]) for m in models},
        "backtest": {
            "status": result.status.value,
            "origins": [origin.isoformat() for origin in result.origins],
            "scale": None if result.scale is None else float(result.scale),
            "models": {m.name: _model_backtest(m) for m in result.models},
        },
    }


def _young(archetype: Archetype, models: Sequence[Forecaster]) -> dict[str, Any]:
    request = request_for(archetype, weeks=YOUNG_WEEKS)
    return {m.name: _forecast(m.forecast([request])[0]) for m in models}


def _with_covariate(archetype: Archetype, models: Sequence[Forecaster]) -> dict[str, Any]:
    """The forecasts for today, without those that the processor can change (see the README)."""
    request = request_for(archetype, covariate=True)
    return {
        m.name: _forecast(m.forecast([request])[0])
        for m in models
        if (m.name, archetype) not in UNSTABLE_WITH_COVARIATE
    }


def _versions(models: Sequence[Forecaster]) -> dict[str, str]:
    request = request_for(Archetype.STEADY)
    found: dict[str, str] = {}
    for model in models:
        found |= model.forecast([request])[0].library_versions
    return dict(sorted(found.items()))


def _build_archetype(archetype: Archetype) -> dict[str, Any]:
    models = [registry.create(name) for name in registry.names() if name != CHRONOS2]
    takers = [m for m in models if m.supports_covariates]
    request = request_for(archetype)
    return {
        "made_with": _versions(models),
        "series": _series(request.series),
        "tiers": _tiers(synthetic_item(archetype)),
        **_models(request, models),
        f"forecasts_after_{YOUNG_WEEKS}_weeks": _young(archetype, models),
        "forecasts_with_covariate": _with_covariate(archetype, takers),
    }


def _build_chronos2() -> dict[str, Any]:
    models = [registry.create(CHRONOS2)]
    return {
        "made_with": _versions(models),
        **{
            archetype.value: {
                **_models(request_for(archetype), models),
                f"forecasts_after_{YOUNG_WEEKS}_weeks": _young(archetype, models),
                "forecasts_with_covariate": _with_covariate(archetype, models),
            }
            for archetype in Archetype
        },
    }


# One file per name.
GOLDENS: dict[str, Callable[[], dict[str, Any]]] = {
    **{archetype.value: partial(_build_archetype, archetype) for archetype in Archetype},
    CHRONOS2: _build_chronos2,
}


# --- comparing ---------------------------------------------------------------------------------


def close(expected: float, actual: float) -> bool:
    return math.isclose(expected, actual, rel_tol=RELATIVE_TOLERANCE, abs_tol=ABSOLUTE_TOLERANCE)


def _same(expected: object, actual: object) -> bool:
    if isinstance(expected, float) and isinstance(actual, float):
        return close(expected, actual)
    return type(expected) is type(actual) and expected == actual


def differences(expected: Any, actual: Any, path: str = "") -> Iterator[str]:
    """One line per value that is not the same, with the way to it."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in [*expected, *(k for k in actual if k not in expected)]:
            where = f"{path} > {key}" if path else key
            if key not in actual:
                yield f"{where}: gone"
            elif key not in expected:
                yield f"{where}: new"
            else:
                yield from differences(expected[key], actual[key], where)
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        if not all(map(_same, expected, actual)):
            yield f"{path}: {expected} is now {actual}"
    elif not _same(expected, actual):
        yield f"{path}: {expected!r} is now {actual!r}"


def without_noise(expected: Any, actual: Any) -> Any:
    """`actual`, but keeping the expected value wherever the two count as the same.

    So an update from another machine changes only the lines that really changed.
    """
    if isinstance(expected, dict) and isinstance(actual, dict):
        return {k: without_noise(expected.get(k), v) for k, v in actual.items()}
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        return list(map(without_noise, expected, actual))
    return expected if _same(expected, actual) else actual


def compare(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """The changes in behaviour. `made_with` is not behaviour: a new version may change nothing."""

    def behaviour(golden: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in golden.items() if k != "made_with"}

    return list(differences(behaviour(expected), behaviour(actual)))


def version_changes(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    return list(differences(expected.get("made_with", {}), actual["made_with"]))


# --- the files ---------------------------------------------------------------------------------


def golden_path(name: str) -> Path:
    return FOLDER / f"{name}.json"


def load(name: str) -> dict[str, Any]:
    """Empty when there is no file yet, so that everything counts as new."""
    path = golden_path(name)
    if not path.exists():
        return {}
    golden: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return golden


def render(value: Any, indent: str = "") -> str:
    """JSON with one line per week or measure, so that a change is easy to review."""
    if not isinstance(value, dict) or not value:
        return json.dumps(value)
    inner = indent + "  "
    rows = [f"{inner}{json.dumps(k)}: {render(v, inner)}" for k, v in value.items()]
    return "{\n" + ",\n".join(rows) + f"\n{indent}}}"


def update(name: str, actual: dict[str, Any]) -> bool:
    """Accepts the changes in one file. False if there was nothing to accept."""
    expected = load(name)
    if not compare(expected, actual):
        return False
    accepted = without_noise(expected, actual)
    golden_path(name).write_text(render(accepted) + "\n", encoding="utf-8", newline="\n")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="The pinned behaviour of the engine.")
    parser.add_argument("names", nargs="*", help=f"some of: {', '.join(GOLDENS)}")
    parser.add_argument("--update", action="store_true", help="accept the changes")
    options = parser.parse_args()
    # Chronos-2 needs its weights, so it runs only when it is named.
    names = options.names or [name for name in GOLDENS if name != CHRONOS2]
    if unknown := [name for name in names if name not in GOLDENS]:
        parser.error(f"no golden file named {', '.join(unknown)}")
    changed = False
    for name in names:
        expected, actual = load(name), GOLDENS[name]()
        changes = compare(expected, actual)
        changed = changed or bool(changes)
        print(f"{name}: {len(changes)} change(s)")
        for line in (*changes, *version_changes(expected, actual)) if changes else ():
            print(f"  {line}")
        if options.update and update(name, actual):
            print(f"  {golden_path(name)} rewritten")
    return int(changed and not options.update)


if __name__ == "__main__":
    raise SystemExit(main())
