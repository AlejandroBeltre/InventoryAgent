"""The days that tests count from.

They are read when they are used. A constant would keep the day on which the tests were loaded,
and a run that goes past midnight UTC would then compare it with the next day.
"""

from datetime import date, timedelta

from django.utils import timezone


def today() -> date:
    return timezone.now().date()


def last_full_day() -> date:
    return today() - timedelta(days=1)


def this_monday() -> date:
    """Of the first week that is not over."""
    return today() - timedelta(days=today().weekday())
