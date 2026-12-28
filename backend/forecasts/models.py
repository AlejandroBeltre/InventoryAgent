"""Stored forecasts (FR-C2, FR-C5, FR-C6, NFR-1).

A `Forecast` is the outcome for one item at one location at one data cutoff: the calibration tier
with its status and reasons and, if the tier allows a forecast, how the forecast was made, what the
model saw and its quantiles. An item at tier 0 gets a row too, without a model or numbers, so that
its tier is on record and never missing. An item whose data raised an error before it had a tier
gets a FAILED row with a null tier.

A `ForecastRun` is one job over every active item of a tenant (`runs.py`), and its forecasts are the
outcome per item.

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

from datetime import date

from catalog.models import Item, Location
from django.conf import settings
from django.db import models
from django.db.models import Q
from tenants.models import TenantOwnedModel
from tenants.soft_delete import SoftDeletableModel

from engine.backtest import BacktestStatus
from engine.forecasting import ForecastStatus
from engine.selection import ChoiceReason
from engine.tiers import Tier, TierStatus
from engine.weekly import missing_sales_weeks

STATUSES = [status.value for status in ForecastStatus]
TIER_STATUSES = [status.value for status in TierStatus]
CHOICES = [reason.value for reason in ChoiceReason]
# PARTIAL and FAILED are statuses of one model inside a backtest, not of the backtest.
BACKTEST_STATUSES = [BacktestStatus.OK.value, BacktestStatus.INSUFFICIENT_DATA.value]


class RunStatus(models.TextChoices):
    QUEUED = "queued", "queued"
    RUNNING = "running", "running"
    SUCCEEDED = "succeeded", "succeeded"
    PARTIAL = "partial", "partial"
    FAILED = "failed", "failed"


WORKING = (RunStatus.QUEUED, RunStatus.RUNNING)
COMPLETED = (RunStatus.SUCCEEDED, RunStatus.PARTIAL)  # every item of the run has its outcome


class RateStatus(models.TextChoices):
    """Whether a run had the exchange rate that its tenant chose. "" when it chose none, and until
    the run starts."""

    AVAILABLE = "available", "available"
    # Recent rates were missing. The run went on without the exchange rate and raised an alert.
    UNAVAILABLE = "unavailable", "unavailable"


class RunError(models.TextChoices):
    """Why a run failed."""

    NO_DEFAULT_LOCATION = "no_default_location", "no_default_location"
    NO_ACTIVE_ITEMS = "no_active_items", "no_active_items"
    NO_FORECASTS = "no_forecasts", "no_forecasts"  # items failed and none got a forecast
    RUN_FAILED = "run_failed", "run_failed"  # an unexpected error; the worker log has it
    TIMED_OUT = "timed_out", "timed_out"
    STALLED = "stalled", "stalled"  # its worker went silent, or none took it
    QUEUE_UNAVAILABLE = "queue_unavailable", "queue_unavailable"


class ForecastRun(TenantOwnedModel):
    """Written only by `runs.py`."""

    status = models.CharField(max_length=20, choices=RunStatus.choices, default=RunStatus.QUEUED)
    error_code = models.CharField(max_length=40, choices=RunError.choices, blank=True)
    data_cutoff = models.DateField()
    # The last sale of any item up to the cutoff. Null until a worker starts, and without any sale.
    last_sales_date = models.DateField(null=True)
    # The tenant's. A category with its own review period uses that one (policies/).
    review_period_days = models.PositiveSmallIntegerField()
    # Whose public holidays the models could use: the country of the tenant when the run was
    # requested. "" when it had none, and then no forecast of the run uses holidays.
    holiday_country = models.CharField(max_length=2, blank=True)
    # The same for the exchange rate against the euro, and whether it was there when the run
    # started.
    exchange_rate_currency = models.CharField(max_length=3, blank=True)
    exchange_rate_status = models.CharField(
        max_length=20, choices=RateStatus.choices, blank=True, default=""
    )

    total_items = models.PositiveIntegerField(null=True)  # null until a worker starts
    forecast_items = models.PositiveIntegerField(default=0)
    insufficient_items = models.PositiveIntegerField(default=0)
    failed_items = models.PositiveIntegerField(default=0)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    heartbeat_at = models.DateTimeField()  # the last sign of progress

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=RunStatus.values), name="forecastrun_status_valid"
            ),
            models.CheckConstraint(
                condition=(Q(status=RunStatus.FAILED) & Q(error_code__in=RunError.values))
                | (~Q(status=RunStatus.FAILED) & Q(error_code="")),
                name="forecastrun_failed_has_code",
            ),
            models.CheckConstraint(
                condition=Q(status__in=WORKING, finished_at__isnull=True)
                | (~Q(status__in=WORKING) & Q(finished_at__isnull=False)),
                name="forecastrun_ended_has_time",
            ),
            models.CheckConstraint(
                condition=Q(exchange_rate_status="")
                | (Q(exchange_rate_status__in=RateStatus.values) & ~Q(exchange_rate_currency="")),
                name="forecastrun_rate_status_valid",
            ),
            models.UniqueConstraint(
                fields=["tenant"],
                condition=Q(status__in=WORKING),
                name="uniq_forecastrun_one_working_per_tenant",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "-id"], name="forecastrun_recent_idx")]
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"forecast run {self.pk}"

    @property
    def missing_sales_weeks(self) -> tuple[date, ...]:
        """The Mondays of the weeks whose sales the client has not sent. The forecasts cover them
        first, and only then the weeks to plan for."""
        if self.last_sales_date is None:
            return ()
        return missing_sales_weeks(self.last_sales_date, as_of=self.data_cutoff)


class Forecast(SoftDeletableModel):
    # Null only for a forecast that was not made by a run.
    run = models.ForeignKey(
        ForecastRun, null=True, on_delete=models.PROTECT, related_name="forecasts"
    )
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="forecasts")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="forecasts")
    data_cutoff = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    # The calibration tier (engine.tiers). Null and "" when the item failed before it had one.
    tier = models.PositiveSmallIntegerField(null=True, choices=[(t.value, t.name) for t in Tier])
    tier_status = models.CharField(
        max_length=30, blank=True, choices=[(s, s) for s in TIER_STATUSES]
    )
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

    # Why this model (engine.selection). "" when no model was chosen, or not by a run.
    model_choice = models.CharField(max_length=30, blank=True, choices=[(c, c) for c in CHOICES])
    # The comparison that the choice was based on, and its result: the mean pinball loss, in stock
    # units, of the model and of the naive baseline on the same past weeks.
    backtest = models.ForeignKey(
        "Backtest", null=True, on_delete=models.PROTECT, related_name="forecasts"
    )
    model_error = models.DecimalField(max_digits=24, decimal_places=6, null=True)
    baseline_error = models.DecimalField(max_digits=24, decimal_places=6, null=True)
    # The names of the covariates that the model used, because it did better with them in the
    # backtest. Their values are in `inputs`.
    covariates = models.JSONField(default=list)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.CheckConstraint(condition=Q(status__in=STATUSES), name="forecast_status_valid"),
            models.CheckConstraint(
                condition=Q(tier__isnull=False, tier_status__in=TIER_STATUSES)
                | Q(tier__isnull=True, tier_status=""),
                name="forecast_tier_status_valid",
            ),
            models.CheckConstraint(
                condition=(Q(status=ForecastStatus.OK.value) & ~Q(periods=[]))
                | (~Q(status=ForecastStatus.OK.value) & Q(periods=[])),
                name="forecast_numbers_only_when_ok",
            ),
            # A check passes when it is unknown, so a null tier must make each branch false.
            models.CheckConstraint(
                condition=Q(
                    tier__isnull=False,
                    tier=Tier.MANUAL.value,
                    status=ForecastStatus.INSUFFICIENT_DATA.value,
                    model_name="",
                    horizon_weeks__isnull=True,
                    low_level__isnull=True,
                    high_level__isnull=True,
                )
                | (
                    Q(
                        tier__isnull=False,
                        tier__gte=Tier.BASELINE.value,
                        tier__lte=Tier.SEASONAL.value,
                        horizon_weeks__isnull=False,
                        horizon_weeks__gte=1,
                        low_level__isnull=False,
                        high_level__isnull=False,
                    )
                    # An error before a model was chosen, for example in the backtest.
                    & (~Q(model_name="") | Q(status=ForecastStatus.FAILED.value))
                )
                | Q(
                    tier__isnull=True,
                    status=ForecastStatus.FAILED.value,
                    model_name="",
                    horizon_weeks__isnull=True,
                    low_level__isnull=True,
                    high_level__isnull=True,
                ),
                name="forecast_only_from_tier_1",
            ),
            models.CheckConstraint(
                condition=Q(
                    model_choice__in=["", ChoiceReason.TIER_DEFAULT.value],
                    backtest__isnull=True,
                    model_error__isnull=True,
                    baseline_error__isnull=True,
                )
                | Q(
                    model_choice=ChoiceReason.BACKTEST_NOT_POSSIBLE.value,
                    backtest__isnull=False,
                    model_error__isnull=True,
                    baseline_error__isnull=True,
                )
                | Q(
                    model_choice__in=[
                        ChoiceReason.BEST_BACKTEST.value,
                        ChoiceReason.BASELINE_NOT_BEATEN.value,
                    ],
                    backtest__isnull=False,
                    model_error__isnull=False,
                    baseline_error__isnull=False,
                ),
                name="forecast_choice_has_its_backtest",
            ),
            models.CheckConstraint(
                condition=Q(model_choice="") | ~Q(model_name=""),
                name="forecast_choice_has_a_model",
            ),
            models.CheckConstraint(
                condition=Q(covariates=[])
                | Q(model_choice__in=["", ChoiceReason.BEST_BACKTEST.value]),
                name="forecast_covariates_won_a_backtest",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "-created_at"], name="forecast_latest_idx"
            ),
            models.Index(fields=["tenant", "run", "status"], name="forecast_run_idx"),
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"forecast {self.pk} of item {self.item_id}"

    @property
    def low_confidence(self) -> bool | None:
        """No backtest supports the model, as always at tier 1. None if no model was chosen."""
        if not self.model_choice:
            return None
        return self.model_error is None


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
