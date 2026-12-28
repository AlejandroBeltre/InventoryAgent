"""Policy settings of a tenant and of its categories (FR-D2).

One row per tenant (`category` is null, created with the tenant) and at most one per category. A
null value means "not set here", so it is inherited: category, then tenant, then the default. Read
the values that apply through `services.load_policies`, never from a row.

`RiskSettings` has the limits of the risk checks (FR-E2) in the same way: one row per tenant, a null
value means the default, and `services.load_risk_thresholds` has the values that apply.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from catalog.models import Category
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from tenants.models import TenantOwnedModel

# Above one half and below one: a forecast has no other upper quantile (engine QuantileLevels).
SERVICE_LEVEL_MIN = Decimal("0.501")
SERVICE_LEVEL_MAX = Decimal("0.999")
SERVICE_LEVEL_MAX_DIGITS = 4
SERVICE_LEVEL_DECIMAL_PLACES = 3
BUDGET_MIN = Decimal("0.01")
BUDGET_MAX = Decimal("999999999999.99")
BUDGET_MAX_DIGITS = 14
BUDGET_DECIMAL_PLACES = 2
REVIEW_PERIOD_MIN = 1
REVIEW_PERIOD_MAX = 365
PROPOSAL_EXPIRY_MIN = 1
PROPOSAL_EXPIRY_MAX = 90


def _unset_or_between(field: str, low: Decimal | int, high: Decimal | int) -> Q:
    return Q(**{f"{field}__isnull": True}) | Q(**{f"{field}__gte": low, f"{field}__lte": high})


class PolicySettings(TenantOwnedModel):
    category = models.ForeignKey(
        Category, null=True, on_delete=models.PROTECT, related_name="policy_settings"
    )
    # The share of review cycles in which stock should cover demand, for example 0.950.
    service_level = models.DecimalField(
        max_digits=SERVICE_LEVEL_MAX_DIGITS,
        decimal_places=SERVICE_LEVEL_DECIMAL_PLACES,
        null=True,
        validators=[MinValueValidator(SERVICE_LEVEL_MIN), MaxValueValidator(SERVICE_LEVEL_MAX)],
    )
    # The most to spend on purchases in one calendar month, in the currency of the tenant. A
    # category's own cap covers that category only, and the tenant's cap still covers everything.
    monthly_budget_cap = models.DecimalField(
        max_digits=BUDGET_MAX_DIGITS,
        decimal_places=BUDGET_DECIMAL_PLACES,
        null=True,
        validators=[MinValueValidator(BUDGET_MIN), MaxValueValidator(BUDGET_MAX)],
    )
    # Days between two order decisions. The planning horizon is the lead time plus this.
    review_period_days = models.PositiveSmallIntegerField(
        null=True,
        validators=[MinValueValidator(REVIEW_PERIOD_MIN), MaxValueValidator(REVIEW_PERIOD_MAX)],
    )
    # Days in which a new proposal can be approved (FR-F6). Only in the tenant's row: a proposal is
    # for one supplier, so its items can be of several categories. A change is for later proposals.
    proposal_expiry_days = models.PositiveSmallIntegerField(
        null=True,
        validators=[
            MinValueValidator(PROPOSAL_EXPIRY_MIN),
            MaxValueValidator(PROPOSAL_EXPIRY_MAX),
        ],
    )

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"],
                condition=Q(category__isnull=True),
                name="uniq_policysettings_one_for_tenant",
            ),
            models.UniqueConstraint(
                fields=["tenant", "category"],
                name="uniq_policysettings_tenant_category",
                violation_error_code="unique",
                violation_error_message=_("This category already has settings."),
            ),
            models.CheckConstraint(
                condition=_unset_or_between("service_level", SERVICE_LEVEL_MIN, SERVICE_LEVEL_MAX),
                name="policysettings_service_level_range",
            ),
            models.CheckConstraint(
                condition=_unset_or_between("monthly_budget_cap", BUDGET_MIN, BUDGET_MAX),
                name="policysettings_budget_cap_range",
            ),
            models.CheckConstraint(
                condition=_unset_or_between(
                    "review_period_days", REVIEW_PERIOD_MIN, REVIEW_PERIOD_MAX
                ),
                name="policysettings_review_period_range",
            ),
            models.CheckConstraint(
                condition=_unset_or_between(
                    "proposal_expiry_days", PROPOSAL_EXPIRY_MIN, PROPOSAL_EXPIRY_MAX
                ),
                name="policysettings_proposal_expiry_range",
            ),
            models.CheckConstraint(
                condition=Q(proposal_expiry_days__isnull=True) | Q(category__isnull=True),
                name="policysettings_proposal_expiry_tenant_only",
            ),
        ]

    def __str__(self) -> str:
        return f"policy settings {self.pk}"


# The least and the most of every limit. The decimals of a column are those of its bounds.
PERCENT_MAX = Decimal("1000.0")
RISK_LIMITS: Mapping[str, tuple[Any, Any]] = {
    "price_history_days": (1, 1825),
    "price_min_purchases": (1, 100),
    "price_above_medium": (Decimal("0.0"), PERCENT_MAX),
    "price_above_high": (Decimal("0.0"), PERCENT_MAX),
    "price_below_medium": (Decimal("0.0"), Decimal("100.0")),
    "quantity_medium": (Decimal("1.00"), Decimal("100.00")),
    "quantity_high": (Decimal("1.00"), Decimal("100.00")),
    "duplicate_days": (1, 90),
    "duplicate_tolerance": (Decimal("0.0"), Decimal("100.0")),
    "split_days": (1, 90),
    "split_amount": (BUDGET_MIN, BUDGET_MAX),
}
# (the medium limit, the high one): an order reaches the medium one first.
RISK_LIMIT_PAIRS = [
    ("price_above_medium", "price_above_high"),
    ("quantity_medium", "quantity_high"),
]


def _limit_validators(name: str) -> list[Any]:
    low, high = RISK_LIMITS[name]
    return [MinValueValidator(low), MaxValueValidator(high)]


def _count(name: str) -> Any:
    return models.PositiveSmallIntegerField(null=True, validators=_limit_validators(name))


def _amount(name: str, max_digits: int, decimal_places: int) -> Any:
    return models.DecimalField(
        max_digits=max_digits,
        decimal_places=decimal_places,
        null=True,
        validators=_limit_validators(name),
    )


class RiskSettings(TenantOwnedModel):
    """The names and their meaning are those of `engine.risk.RiskThresholds`."""

    price_history_days = _count("price_history_days")
    price_min_purchases = _count("price_min_purchases")
    price_above_medium = _amount("price_above_medium", 5, 1)
    price_above_high = _amount("price_above_high", 5, 1)
    price_below_medium = _amount("price_below_medium", 5, 1)
    quantity_medium = _amount("quantity_medium", 5, 2)
    quantity_high = _amount("quantity_high", 5, 2)
    duplicate_days = _count("duplicate_days")
    duplicate_tolerance = _amount("duplicate_tolerance", 5, 1)
    split_days = _count("split_days")
    split_amount = _amount("split_amount", BUDGET_MAX_DIGITS, BUDGET_DECIMAL_PLACES)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant"], name="uniq_risksettings_tenant"),
            *(
                models.CheckConstraint(
                    condition=_unset_or_between(name, low, high), name=f"risksettings_{name}_range"
                )
                for name, (low, high) in RISK_LIMITS.items()
            ),
            *(
                models.CheckConstraint(
                    condition=Q(**{f"{medium}__isnull": True})
                    | Q(**{f"{high}__isnull": True})
                    | Q(**{f"{medium}__lte": models.F(high)}),
                    name=f"risksettings_{medium}_lte_high",
                )
                for medium, high in RISK_LIMIT_PAIRS
            ),
        ]

    def __str__(self) -> str:
        return f"risk settings {self.pk}"
