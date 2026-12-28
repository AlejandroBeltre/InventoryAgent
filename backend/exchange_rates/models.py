"""Daily exchange rates, the same for every tenant (S4-03, FR-C4).

A forecast signal only: no amount is ever converted with them. Written only by `services.refresh`.
A forecast keeps the values that it used, so a later correction here changes no stored forecast.
"""

from __future__ import annotations

from django.db import models


class ExchangeRate(models.Model):
    """How much of `currency` one euro bought on a day. A day without a rate has no row."""

    currency = models.CharField(max_length=3)  # ISO 4217
    date = models.DateField()
    rate = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["currency", "date"], name="uniq_exchangerate_day"),
            models.CheckConstraint(
                condition=models.Q(rate__gt=0), name="exchangerate_rate_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date} EUR/{self.currency} {self.rate}"
