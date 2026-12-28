"""Keep the daily rates and hand them to a forecast run (S4-03)."""

from __future__ import annotations

from datetime import date, timedelta

from audit.services import record_platform_event
from django.db import transaction
from django.db.models import Max

from . import ecb
from .models import ExchangeRate

# The first day that is stored: older than any sales history that a client is likely to import.
FIRST_DAY = date(2010, 1, 1)
# Each fetch reads some stored days again, so that a correction by the bank arrives here too.
OVERLAP = timedelta(days=14)
# The bank publishes nothing on weekends and holidays; the longest pause, at Easter, is 5 days.
MAX_AGE = timedelta(days=7)


class RatesNotCurrent(Exception):
    """The stored rates end too long before the day they are needed for, or there are none."""


def refresh(currency: str) -> int:
    """Fetch the days that are missing. Returns how many rows were added or corrected.

    A change is recorded in the platform audit log, and so is a failure, which is then raised.
    """
    latest = ExchangeRate.objects.filter(currency=currency).aggregate(day=Max("date"))["day"]
    since = FIRST_DAY if latest is None else latest - OVERLAP
    try:
        fetched = ecb.fetch_rates(currency, since)
    except ecb.RatesUnavailable as exc:
        with transaction.atomic():
            record_platform_event(
                event_type="exchange_rates.fetch_failed",
                actor=None,
                payload={"currency": currency, "reason": exc.reason},
            )
        raise
    with transaction.atomic():
        stored = {
            row.date: row for row in ExchangeRate.objects.filter(currency=currency, date__gte=since)
        }
        added, corrected = [], []
        for day, rate in sorted(fetched.items()):
            row = stored.get(day)
            if row is None:
                added.append(ExchangeRate(currency=currency, date=day, rate=rate))
            elif row.rate != rate:
                row.rate = rate
                corrected.append(row)
        if added or corrected:
            ExchangeRate.objects.bulk_create(added)
            ExchangeRate.objects.bulk_update(corrected, ["rate"])
            record_platform_event(
                event_type="exchange_rates.fetched",
                actor=None,
                payload={
                    "currency": currency,
                    "added": len(added),
                    "corrected": len(corrected),
                },
            )
    return len(added) + len(corrected)


def rates_until(currency: str, day: date) -> dict[date, float]:
    """The rates known at the end of `day`. Raises RatesNotCurrent if they end long before it."""
    rows = ExchangeRate.objects.filter(currency=currency, date__lte=day)
    rates = {known: float(rate) for known, rate in rows.values_list("date", "rate")}
    if not rates or max(rates) < day - MAX_AGE:
        raise RatesNotCurrent(currency)
    return rates
