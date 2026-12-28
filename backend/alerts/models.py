"""Alerts: something went wrong in the background and a person should know (NFR-1).

An alert is a record of an event, not of a state, so it never changes. It holds a code and its
parameters; `messages.py` says it in the reader's language. Raise one with `services.raise_alert`,
in the transaction that records the problem itself.
"""

from __future__ import annotations

from django.db import models
from tenants.models import TenantOwnedModel


class Code(models.TextChoices):
    # params: run, reason (a code of forecasts.models.RunError)
    FORECAST_RUN_FAILED = "forecast_run_failed", "forecast_run_failed"
    # params: run, failed, total
    FORECAST_RUN_PARTIAL = "forecast_run_partial", "forecast_run_partial"
    # params: run, failed, total
    PROPOSAL_RUN_PARTIAL = "proposal_run_partial", "proposal_run_partial"
    # params: run (a proposal run), failed, total
    RISK_CHECK_FAILED = "risk_check_failed", "risk_check_failed"
    # params: run, currency (a code of tenants.models.RateCurrency)
    FORECAST_RUN_WITHOUT_RATES = "forecast_run_without_rates", "forecast_run_without_rates"


class Alert(TenantOwnedModel):
    code = models.CharField(max_length=40, choices=Code.choices)
    params = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(code__in=Code.values), name="alert_code_valid"
            )
        ]
        indexes = [models.Index(fields=["tenant", "-id"], name="alert_recent_idx")]
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"alert {self.pk}: {self.code}"
