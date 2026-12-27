"""Which model forecasts an item until backtests choose one per item (S4-01).

    demand with many weeks without sales    tsb
    other demand at tier 1                  naive
    other demand at tier 2 and 3            auto_ets

* Tier 1 has too little history to trust a trend, so it gets the models that the calibration tiers
  allow there. No default model is seasonal.
* "Many weeks without sales" is the usual limit for intermittent demand: on average more than 1.32
  weeks from one week with sales to the next. TSB is the intermittent model whose forecast falls
  when an item stops selling. It needs 16 observed weeks; a shorter history counts as other demand.
* Chronos-2 is never a default, also not for a tenant that has it switched on.

The model is stored with each forecast. If it fails, the item fails: no other one takes its place.
"""

from __future__ import annotations

from engine.tiers import Tier
from engine.weekly import WeeklySeries

INTERMITTENT = "tsb"
INTERMITTENT_MIN_WEEKS = 16  # the least that the model accepts; a test compares them
INTERMITTENT_INTERVAL = 1.32
BASELINE = "naive"
REGULAR = "auto_ets"


def default_model(tier: Tier, series: WeeklySeries) -> str:
    observed = [demand for demand in series.demand if demand is not None]
    with_sales = sum(demand > 0 for demand in observed)
    if (
        len(observed) >= INTERMITTENT_MIN_WEEKS
        and len(observed) > INTERMITTENT_INTERVAL * with_sales
    ):
        return INTERMITTENT
    return BASELINE if tier <= Tier.BASELINE else REGULAR
