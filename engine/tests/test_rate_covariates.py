"""The weekly covariate from daily exchange rates (FR-C4)."""

from __future__ import annotations

from datetime import date

import pytest
from test_forecaster_contract import series

from engine.rate_covariates import rate_covariate

# The helper's series starts on Monday 2026-01-05.
RATES = {
    date(2026, 1, 2): 1.0,
    date(2026, 1, 9): 1.25,  # a Friday: the last of the first week
    date(2026, 1, 19): 1.0,
    date(2026, 1, 25): 1.5,  # the Sunday of the third week
}


def test_a_week_has_its_last_rate_and_a_gap_repeats_the_one_before() -> None:
    found = rate_covariate("eur_usd", RATES, series([1] * 3), 2)
    assert found is not None
    assert found.past == pytest.approx((100, 100, 120))
    assert found.future == pytest.approx((120, 120))
    assert (found.group, found.known_ahead) == ("exchange_rate", False)


def test_a_rate_that_is_already_known_after_the_history_is_used() -> None:
    found = rate_covariate("eur_usd", RATES, series([1] * 2), 2)
    assert found is not None and found.future == pytest.approx((120, 120))


@pytest.mark.parametrize("rates", [{}, {date(2026, 1, 12): 1.0}])
def test_a_history_that_starts_before_the_rates_has_no_covariate(rates: dict[date, float]) -> None:
    assert rate_covariate("eur_usd", rates, series([1] * 3), 2) is None


def test_an_empty_history_has_no_covariate() -> None:
    assert rate_covariate("eur_usd", RATES, series([]), 2) is None
