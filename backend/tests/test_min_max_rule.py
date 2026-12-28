"""S4-08 (FR-C5, FR-D1): a buyer sets a minimum and a maximum per item, for use at tier 0.

Reads and writes across tenants are in the production registry (tests/harness/endpoints.py). The
calculation itself is tested in engine/tests/test_min_max.py."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from audit.models import AuditEvent
from catalog.models import Item
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from forecasts.models import Forecast
from policies.services import min_max_rule
from tenants.context import tenant_context

from engine.min_max import MinMaxInputs, MinMaxReason, plan_min_max
from engine.policy import PolicyStatus
from engine.tiers import Tier
from tests.harness.world import World
from tests.test_forecast_runs import make_item, start

D = Decimal


def patch(world: World, item: Item, role: str = "buyer", **body: Any) -> Any:
    url = reverse("catalog:item-detail", kwargs={"pk": item.pk})
    return World.client_for(world.a.users[role]).patch(url, body, format="json")


@pytest.fixture
def item(world: World) -> Item:
    assert isinstance(world.a.item, Item)
    return world.a.item


def test_a_buyer_sets_changes_and_removes_the_rule(world: World, item: Item) -> None:
    answers = [
        patch(world, item, min_stock="10", max_stock="40.5"),
        patch(world, item, max_stock="50"),  # one half: judged with the stored other half
        patch(world, item, name="Renamed"),  # leaves the rule alone
        patch(world, item, min_stock=None, max_stock=None),
    ]
    assert [(a.status_code, a.json()["min_stock"], a.json()["max_stock"]) for a in answers] == [
        (200, "10.000", "40.500"),
        (200, "10.000", "50.000"),
        (200, "10.000", "50.000"),
        (200, None, None),
    ]
    with tenant_context(world.a.tenant):
        events = AuditEvent.objects.filter(event_type="item.updated").order_by("id")
        assert [event.actor_id for event in events] == [world.a.users["buyer"].pk] * 4
        assert events[0].payload["changes"] == {
            "min_stock": {"old": None, "new": "10.000"},
            "max_stock": {"old": None, "new": "40.500"},
        }


@pytest.mark.parametrize("role", ["approver", "viewer"])
def test_other_roles_cannot_set_it(world: World, item: Item, role: str) -> None:
    assert patch(world, item, role, min_stock="1", max_stock="2").status_code == 403


@pytest.mark.parametrize(
    ("body", "field", "code"),
    [
        ({"min_stock": "5"}, "max_stock", "min_max_incomplete"),
        ({"max_stock": "5"}, "min_stock", "min_max_incomplete"),
        ({"min_stock": "5", "max_stock": None}, "max_stock", "min_max_incomplete"),
        ({"min_stock": "5", "max_stock": "4.999"}, "max_stock", "max_below_min"),
        ({"min_stock": "0", "max_stock": "5"}, "min_stock", "min_value"),
        ({"min_stock": "1.0001", "max_stock": "5"}, "min_stock", "max_decimal_places"),
        ({"min_stock": 1.5, "max_stock": "5"}, "min_stock", "float_not_allowed"),
    ],
)
def test_a_wrong_rule_is_refused_and_not_audited(
    world: World, item: Item, body: dict[str, Any], field: str, code: str
) -> None:
    answer = patch(world, item, **body)
    assert answer.status_code == 400, answer.content
    assert {name: e[0]["code"] for name, e in answer.json()["errors"].items()} == {field: code}
    with tenant_context(world.a.tenant):
        assert not AuditEvent.objects.exists()


def test_half_a_stored_rule_cannot_be_removed_or_crossed(world: World, item: Item) -> None:
    assert patch(world, item, min_stock="10", max_stock="40").status_code == 200
    for body, code in (
        ({"max_stock": None}, "min_max_incomplete"),
        ({"max_stock": "9"}, "max_below_min"),
        ({"min_stock": "41"}, "max_below_min"),
    ):
        answer = patch(world, item, **body)
        assert answer.status_code == 400
        assert answer.json()["errors"]["max_stock"][0]["code"] == code


@pytest.mark.parametrize(
    ("low", "high"), [("5", None), (None, "5"), ("5", "4"), ("0", "5"), ("-2", "-1")]
)
def test_the_model_and_the_database_refuse_a_wrong_rule(
    world: World, item: Item, low: str | None, high: str | None
) -> None:
    item.min_stock = None if low is None else D(low)
    item.max_stock = None if high is None else D(high)
    with tenant_context(world.a.tenant):
        with pytest.raises(ValidationError):
            item.full_clean(exclude=["tenant"])
        with pytest.raises(IntegrityError), transaction.atomic():
            item.save()


def test_only_tier_0_items_with_a_rule_get_a_manual_plan(world: World) -> None:
    """From the outcome of a real run to the plan. The rule does not change the forecast status."""
    tenant = world.a.tenant
    with tenant_context(tenant):
        Item.objects.update(is_active=False)
    names = {"RULE": 2, "NO-RULE": 2, "FORECAST": 40}
    for sku, weeks in names.items():
        made = make_item(tenant, sku, weeks=weeks)
        if sku != "NO-RULE":
            assert patch(world, made, min_stock="10", max_stock="40").status_code == 200
    assert start(world).status_code == 202

    with tenant_context(tenant):
        forecasts = {f.item.sku: f for f in Forecast.objects.select_related("item")}
        assert set(forecasts) == set(names)

        def plan(sku: str) -> Any:
            forecast = forecasts[sku]
            cutoff: date = forecast.data_cutoff
            inputs = MinMaxInputs(D("1"), D("12"), D("4"), cutoff, D("0"), cutoff)
            return plan_min_max(Tier(forecast.tier), min_max_rule(forecast.item), inputs)

        assert {sku: forecasts[sku].status for sku in ("RULE", "NO-RULE")} == {
            "RULE": "INSUFFICIENT_DATA",
            "NO-RULE": "INSUFFICIENT_DATA",
        }
        ordered = plan("RULE")
        assert (ordered.basis, ordered.numbers.quantity) == ("MANUAL_RULE", D("36.000"))
        nothing = plan("NO-RULE")
        assert (nothing.reason, nothing.status, nothing.numbers) == (
            MinMaxReason.NO_RULE,
            PolicyStatus.INSUFFICIENT_DATA,
            None,
        )
        with pytest.raises(ValueError, match="only for tier 0"):
            plan("FORECAST")
