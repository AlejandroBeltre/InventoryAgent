"""The scheduled fetch of the exchange rates."""

from __future__ import annotations

from celery import shared_task
from tenants.models import RateCurrency

from . import services
from .ecb import RatesUnavailable


class FetchFailed(RuntimeError):
    """Names the currencies and the reasons. The next scheduled fetch tries again."""


@shared_task(name="exchange_rates.fetch")
def fetch_exchange_rates() -> int:
    """Every currency that a tenant can choose. One that fails does not stop the others."""
    changed, failed = 0, []
    for currency in RateCurrency.values:
        try:
            changed += services.refresh(currency)
        except RatesUnavailable as exc:
            failed.append(f"{currency}: {exc.reason}")
    if failed:
        raise FetchFailed("; ".join(failed))
    return changed
