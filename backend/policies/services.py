"""The policy settings and rules that apply to an item (FR-D2, FR-C5).

A setting comes from the category, else from the tenant, else it is the default. A limit of the risk
checks (FR-E2) comes from the tenant, else it is the default. The manual min/max rule belongs to one
item and is never inherited.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from catalog.models import Item
from django.forms.models import model_to_dict
from tenants.models import Currency

from engine.min_max import MinMaxRule
from engine.risk import RiskThresholds

from .models import RISK_LIMITS, PolicySettings, RiskSettings

# Proposed defaults, not confirmed by the owner. There is no default budget cap: null is no cap.
DEFAULT_SERVICE_LEVEL = Decimal("0.950")
DEFAULT_REVIEW_PERIOD_DAYS = 7
DEFAULT_PROPOSAL_EXPIRY_DAYS = 7
_NOTHING_SET = PolicySettings()
# How much the orders to one supplier may reach together in a few days: about the same value in each
# currency. The other default limits are those of RiskThresholds.
DEFAULT_SPLIT_AMOUNTS: Mapping[str, Decimal] = {
    Currency.DOP: Decimal("600000.00"),
    Currency.USD: Decimal("10000.00"),
    Currency.EUR: Decimal("10000.00"),
}


class Source(StrEnum):
    CATEGORY = "category"
    TENANT = "tenant"
    DEFAULT = "default"


@dataclass(frozen=True)
class Setting[T]:
    value: T
    source: Source


@dataclass(frozen=True)
class Policy:
    service_level: Setting[Decimal]
    # The source also says what the cap covers: a category's own cap covers that category, and a
    # tenant's cap covers all purchases of the tenant, those of capped categories included.
    monthly_budget_cap: Setting[Decimal | None]
    review_period_days: Setting[int]
    proposal_expiry_days: Setting[int]  # never from the category


class Policies:
    """The settings of one tenant, read once. Use one instance for a whole run."""

    def __init__(self, rows: Iterable[PolicySettings]) -> None:
        self._rows = {row.category_id: row for row in rows}

    def for_category(self, category_id: int | None) -> Policy:
        """The policy of an item's category. None: an item without one, so the tenant's policy."""
        tenant = self._rows.get(None, _NOTHING_SET)
        own = _NOTHING_SET if category_id is None else self._rows.get(category_id, _NOTHING_SET)
        return Policy(
            service_level=_first(own.service_level, tenant.service_level, DEFAULT_SERVICE_LEVEL),
            monthly_budget_cap=_first(own.monthly_budget_cap, tenant.monthly_budget_cap, None),
            review_period_days=_first(
                own.review_period_days, tenant.review_period_days, DEFAULT_REVIEW_PERIOD_DAYS
            ),
            proposal_expiry_days=_first(
                None, tenant.proposal_expiry_days, DEFAULT_PROPOSAL_EXPIRY_DAYS
            ),
        )

    def budget_caps(self) -> dict[int | None, Decimal]:
        """Every cap that is set, by category. None: the tenant's, which covers everything."""
        return {
            category_id: row.monthly_budget_cap
            for category_id, row in self._rows.items()
            if row.monthly_budget_cap is not None
        }


def _first[T](own: T | None, of_tenant: T | None, default: T) -> Setting[T]:
    if own is not None:
        return Setting(own, Source.CATEGORY)
    if of_tenant is not None:
        return Setting(of_tenant, Source.TENANT)
    return Setting(default, Source.DEFAULT)


def min_max_rule(item: Item) -> MinMaxRule | None:
    """The manual rule of an item for `engine.min_max.plan_min_max`. None: nobody set one."""
    if item.min_stock is None or item.max_stock is None:
        return None
    return MinMaxRule(item.min_stock, item.max_stock)


def load_policies() -> Policies:
    """All settings of the current tenant, in one query."""
    return Policies(PolicySettings.objects.all())


def risk_thresholds(row: RiskSettings, currency_code: str | None) -> RiskThresholds:
    """The limits that apply with these settings.

    The amount of split orders has a default for each currency. A tenant without a currency has none
    until somebody sets it. Raises ValueError for a medium limit above its high one: the API refuses
    it, but a later change of a default could bring one about.
    """
    limits = model_to_dict(row, fields=RISK_LIMITS)
    own = {name: value for name, value in limits.items() if value is not None}
    if currency_code is not None:
        own.setdefault("split_amount", DEFAULT_SPLIT_AMOUNTS[currency_code])
    return RiskThresholds(**own)


def load_risk_thresholds(currency_code: str | None) -> RiskThresholds:
    """The limits of the current tenant. `currency_code`: that of the amounts to check."""
    return risk_thresholds(RiskSettings.objects.get(), currency_code)
