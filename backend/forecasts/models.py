"""Stored forecasts (FR-C2, FR-C5, FR-C6, NFR-1).

A `Forecast` is the outcome for one item at one location at one data cutoff: the calibration tier
with its status and reasons and, if the tier allows a forecast, how the forecast was made, what the
model saw and its quantiles. An item at tier 0 gets a row too, without a model or numbers, so that
its tier is on record and never missing.

Two different statuses: `status` says whether there are numbers, and `tier_status` carries the
warnings about the data (stale, contradicting stock records). A forecast that is OK can have such a
warning, so show both.

A row never changes. A database trigger refuses every update except the support deletion mark, so a
proposal can point at the forecast it was computed from. Making the forecast again adds a row.
Write with `services.save_forecasts`, which checks that the tier, the inputs and the result belong
together.

`periods` and `inputs` are JSON because they are always read whole and belong to this one row. The
quantities in them are strings, exact to 3 decimals; read them through `services.stored_result`.
"""

from __future__ import annotations

from catalog.models import Item, Location
from django.db import models
from django.db.models import Q
from tenants.soft_delete import SoftDeletableModel

from engine.backtest import BacktestStatus
from engine.forecasting import ForecastStatus
from engine.tiers import Tier, TierStatus

STATUSES = [status.value for status in ForecastStatus]
TIER_STATUSES = [status.value for status in TierStatus]
# PARTIAL and FAILED are statuses of one model inside a backtest, not of the backtest.
BACKTEST_STATUSES = [BacktestStatus.OK.value, BacktestStatus.INSUFFICIENT_DATA.value]


class Forecast(SoftDeletableModel):
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="forecasts")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="forecasts")
    data_cutoff = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    # The calibration tier (engine.tiers)
    tier = models.PositiveSmallIntegerField(choices=[(t.value, t.name) for t in Tier])
    tier_status = models.CharField(max_length=30, choices=[(s, s) for s in TIER_STATUSES])
    tier_reasons = models.JSONField()  # [code]
    tier_needs = models.JSONField()  # [{code, have, required}]: what would raise the tier
    # Set only when stale data lowered the tier.
    demoted_from = models.PositiveSmallIntegerField(null=True, choices=tier.choices)
    last_data_date = models.DateField(null=True)

    # The forecast (engine.forecasting). At tier 0 there is none: model_name is "".
    status = models.CharField(max_length=30, choices=[(s, s) for s in STATUSES])
    message = models.TextField(blank=True)  # why it is not OK; for logs, not for the interface
    model_name = models.CharField(max_length=100, blank=True)
    parameters = models.JSONField(default=dict)
    library_versions = models.JSONField(default=dict)
    horizon_weeks = models.PositiveSmallIntegerField(null=True)
    low_level = models.FloatField(null=True)
    high_level = models.FloatField(null=True)
    periods = models.JSONField(default=list)  # [{week_start, low, median, high}]
    inputs = models.JSONField(default=dict)  # what the model saw (engine.forecasting.snapshot)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.CheckConstraint(condition=Q(status__in=STATUSES), name="forecast_status_valid"),
            models.CheckConstraint(
                condition=Q(tier_status__in=TIER_STATUSES), name="forecast_tier_status_valid"
            ),
            models.CheckConstraint(
                condition=(Q(status=ForecastStatus.OK.value) & ~Q(periods=[]))
                | (~Q(status=ForecastStatus.OK.value) & Q(periods=[])),
                name="forecast_numbers_only_when_ok",
            ),
            models.CheckConstraint(
                condition=Q(
                    tier=Tier.MANUAL.value,
                    status=ForecastStatus.INSUFFICIENT_DATA.value,
                    model_name="",
                    horizon_weeks__isnull=True,
                    low_level__isnull=True,
                    high_level__isnull=True,
                )
                | (
                    Q(
                        tier__gte=Tier.BASELINE.value,
                        tier__lte=Tier.SEASONAL.value,
                        horizon_weeks__isnull=False,
                        horizon_weeks__gte=1,
                        low_level__isnull=False,
                        high_level__isnull=False,
                    )
                    & ~Q(model_name="")
                ),
                name="forecast_only_from_tier_1",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "-created_at"], name="forecast_latest_idx"
            )
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"forecast {self.pk} of item {self.item_id}"


class Backtest(SoftDeletableModel):
    """How well each model would have forecast one item at one location in the past (FR-C3, AC-6).

    One row per item, location and run, with every model that was tried, next to the naive baseline.
    `engine.backtest` explains the measures. Like a forecast, a row never changes: testing again
    adds one. `config` and `inputs` are enough to run it again. Write with
    `backtests.save_backtests` and read with `backtests.stored_backtest`.
    """

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="backtests")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="backtests")
    data_cutoff = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    status = models.CharField(max_length=30, choices=[(s, s) for s in BACKTEST_STATUSES])
    message = models.TextField(blank=True)  # why it is not OK; for logs, not for the interface
    horizon_weeks = models.PositiveSmallIntegerField()
    low_level = models.FloatField()
    high_level = models.FloatField()
    config = models.JSONField()  # engine.backtest.BacktestConfig
    origins = models.JSONField(default=list)  # [date]: the last day the models saw, oldest first
    # What the scaled measures are divided by. Null when there is no scale.
    scale = models.DecimalField(max_digits=24, decimal_places=6, null=True)
    results = models.JSONField(default=list)  # one object per model, the baseline first
    inputs = models.JSONField()  # the series and covariates (engine.forecasting.snapshot)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=(Q(status=BacktestStatus.OK.value) & ~Q(results=[]) & ~Q(origins=[]))
                | Q(
                    status=BacktestStatus.INSUFFICIENT_DATA.value,
                    results=[],
                    origins=[],
                    scale__isnull=True,
                ),
                name="backtest_numbers_only_when_ok",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "-created_at"], name="backtest_latest_idx"
            )
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"backtest {self.pk} of item {self.item_id}"
