"""The policy settings and rules that apply to an item (FR-D2, FR-C5).

A setting comes from the category, else from the tenant, else it is the default. The manual min/max
rule belongs to one item and is never inherited.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from catalog.models import Item

from engine.min_max import MinMaxRule

from .models import PolicySettings

# Proposed defaults, not confirmed by the owner. There is no default budget cap: null is no cap.
DEFAULT_SERVICE_LEVEL = Decimal("0.950")
DEFAULT_REVIEW_PERIOD_DAYS = 7
DEFAULT_PROPOSAL_EXPIRY_DAYS = 7
_NOTHING_SET = PolicySettings()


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
