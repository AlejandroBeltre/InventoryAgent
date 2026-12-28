"""The weekly covariates from a country's holidays (FR-C4)."""

from __future__ import annotations

import pytest
from test_forecaster_contract import series

from engine.calendar_covariates import (
    UnknownCountryError,
    calendar_covariates,
    supported_countries,
)

# The helper's series starts on Monday 2026-01-05.


def test_the_weeks_of_the_dominican_republic() -> None:
    found = {c.name: c for c in calendar_covariates("DO", series([1] * 4), 2)}
    assert list(found) == ["holidays", "holidays_next_week", "month_end"]
    assert all(c.known_ahead and c.group == "calendar" for c in found.values())
    # January 5 (Reyes, moved from Tuesday), 21 (Altagracia), 26 (Duarte) and February 27.
    assert found["holidays"].past == (1, 0, 1, 1)
    assert found["holidays"].future == (0, 0)
    assert found["holidays_next_week"].past == (0, 1, 1, 0)
    assert found["holidays_next_week"].future == (0, 0)
    assert found["month_end"].past == (0, 0, 0, 1)  # January 31 is in the week of the 26th
    assert found["month_end"].future == (0, 0)


def test_the_future_follows_the_last_week_of_the_history_over_a_year_end() -> None:
    found = {c.name: c for c in calendar_covariates("US", series([1] * 50), 4)}
    # Weeks of December 21 and 28, then January 4 and 11.
    assert found["holidays"].future == (1, 1, 0, 0)
    assert found["holidays_next_week"].future == (1, 0, 0, 1)  # Martin Luther King Day, the 18th
    assert found["month_end"].future == (0, 1, 0, 0)


def test_every_holiday_of_a_week_counts() -> None:
    found = {c.name: c for c in calendar_covariates("JP", series([1] * 18), 1)}
    assert found["holidays"].past[-1] == 3  # May 4, 5 and 6


def test_an_empty_history_has_no_covariates() -> None:
    assert calendar_covariates("DO", series([]), 2) == ()


@pytest.mark.parametrize("country", ["", "XX", "do", "DOM"])
def test_a_country_without_a_calendar_is_refused(country: str) -> None:
    with pytest.raises(UnknownCountryError):
        calendar_covariates(country, series([1]), 1)
    assert country not in supported_countries()


def test_the_countries_have_two_letter_codes() -> None:
    assert {"DO", "US", "ES"} <= supported_countries()
    assert all(len(c) == 2 and c.isupper() for c in supported_countries())
